"""Exact residual GS allocation, used only for new connections.

Retained connections have already consumed capacity. The sparse flow graph
maximizes GS coverage, satellite coverage, edge count, optional new shell coverage,
then avoids contacts predicted to expire early and prefers higher elevation.
It has one arc per actual candidate, never a full GS-by-satellite table.
"""
from collections import defaultdict
from heapq import heappop, heappush


def allocate_ground_links(edges, ground_capacity, satellite_capacity,
                          covered_ground, covered_satellites, *, ungrounded_shell_by_satellite=None,
                          short_contacts=()):
    """edges contains (GS, satellite, elevation, candidate); capacities are remaining."""
    edges = sorted(edges, key=lambda edge: (edge[0], edge[1]))
    if not edges:
        return ()
    # One extra lasting connection outweighs all differences in total elevation
    # at equal coverage and fill. Short contacts remain eligible for every slot.
    angular_span = 180_000_000  # microdegrees in [-90, 90]
    continuity_bonus = len(edges) * angular_span + 1 if short_contacts else 0
    edges = [(ground, sat, round((angle + 90) * 1_000_000)
              + (continuity_bonus if (ground, sat) not in short_contacts else 0), candidate)
             for ground, sat, angle, candidate in edges]
    # Two sites can compete only when connected by shared candidate satellites.
    # Each of the four objectives is additive across disconnected parts.
    parent = {ground: ground for ground, _, _, _ in edges}

    def root(ground):
        while parent[ground] != ground:
            parent[ground] = parent[parent[ground]]
            ground = parent[ground]
        return ground

    owner = {}
    for ground, satellite, _, _ in edges:
        other = owner.setdefault(satellite, ground)
        parent[root(ground)] = root(other)
    parts = defaultdict(list)
    for edge in edges:
        parts[root(edge[0])].append(edge)
    selected = []
    for part in parts.values():
        chosen = _allocate_component(part, ground_capacity, satellite_capacity,
                                     covered_ground, covered_satellites)
        if len(parts) > 1 and 0 < len(chosen) < len(part):
            # A disconnected flow can pick a different tied solution. Penalize
            # each chosen edge by one unit below every primary objective to
            # check uniqueness. Preserve the legacy whole-graph choice on ties.
            chosen_pairs = {(edge[0], edge[1]) for edge in chosen}
            alternate = _allocate_component(part, ground_capacity, satellite_capacity,
                                            covered_ground, covered_satellites, chosen_pairs)
            if alternate != chosen:
                original = _allocate_component(edges, ground_capacity, satellite_capacity,
                                               covered_ground, covered_satellites)
                selected = original
                break
        selected.extend(chosen)
    # The old elevation optimum usually covers all available shells already.
    # Re-solve globally only if one is missing: two independent station groups
    # may compete for the same one-time shell reward.
    if ungrounded_shell_by_satellite:
        missing = {ungrounded_shell_by_satellite[s] for _, s, _, _ in edges
                   if s in ungrounded_shell_by_satellite}
        missing.difference_update(ungrounded_shell_by_satellite.get(edge[1]) for edge in selected)
        if missing:
            selected = _allocate_component(edges, ground_capacity, satellite_capacity,
                                           covered_ground, covered_satellites,
                                           shell_by_satellite=ungrounded_shell_by_satellite)
    selected.sort(key=lambda edge: (edge[0], edge[1]))
    return tuple(edge[3] for edge in selected)


def _allocate_component(edges, ground_capacity, satellite_capacity, covered_ground, covered_satellites,
                        penalized_pairs=None, shell_by_satellite=None):
    grounds = sorted({edge[0] for edge in edges})
    satellites = sorted({edge[1] for edge in edges})
    ground_row = {node: index + 1 for index, node in enumerate(grounds)}
    satellite_row = {node: len(grounds) + index + 1 for index, node in enumerate(satellites)}
    source = 0
    shell_start = 1 + len(grounds) + len(satellites)
    shells = sorted({shell_by_satellite[s] for s in satellites if s in shell_by_satellite}) if shell_by_satellite else []
    shell_row = {shell: shell_start + index for index, shell in enumerate(shells)}
    sink = shell_start + len(shells)
    graph = [[] for _ in range(sink + 1)]

    def add_edge(start, end, capacity, cost):
        forward = [end, len(graph[end]), capacity, cost]
        reverse = [start, len(graph[start]), 0, -cost]
        graph[start].append(forward)
        graph[end].append(reverse)
        return forward

    # Integer weights bound every lower-priority objective, avoiding rounding
    # ambiguities in the shortest-path comparisons. Elevation resolves to 1 µdeg.
    max_quality = max(180_000_000, max(edge[2] for edge in edges))
    shell_weight = len(edges) * max_quality + 1
    edge_weight = (len(shells) + 1) * shell_weight
    satellite_weight = (len(edges) + 1) * edge_weight
    ground_weight = (len(satellites) + 1) * satellite_weight
    scale = len(edges) + 1 if penalized_pairs is not None else 1
    for ground in grounds:
        capacity = ground_capacity[ground]
        if capacity:
            reward = 0 if ground in covered_ground else ground_weight
            add_edge(source, ground_row[ground], 1, -reward * scale)
            if capacity > 1:
                add_edge(source, ground_row[ground], capacity - 1, 0)
    pair_arcs = []
    for edge in edges:
        ground, satellite, quality, _ = edge
        cost = (-edge_weight - quality) * scale
        if penalized_pairs is not None and (ground, satellite) in penalized_pairs:
            cost += 1
        arc = add_edge(ground_row[ground], satellite_row[satellite], 1, cost)
        pair_arcs.append((arc, edge))
    for satellite in satellites:
        capacity = satellite_capacity[satellite]
        if capacity:
            reward = 0 if satellite in covered_satellites else satellite_weight
            output = shell_row.get(shell_by_satellite.get(satellite), sink) if shell_by_satellite else sink
            add_edge(satellite_row[satellite], output, 1, -reward * scale)
            if capacity > 1:
                add_edge(satellite_row[satellite], output, capacity - 1, 0)

    for row in shell_row.values():
        add_edge(row, sink, 1, -shell_weight * scale)
        add_edge(row, sink, len(edges), 0)

    # Initial graph is a forward DAG. These feasible shortest-path potentials
    # make subsequent residual edge costs nonnegative for Dijkstra.
    potential = [0] * len(graph)
    for node in range(len(graph)):
        for target, _, capacity, cost in graph[node]:
            if capacity:
                potential[target] = min(potential[target], potential[node] + cost)
    while True:
        distance = [None] * len(graph)
        previous = [None] * len(graph)
        distance[source] = 0
        queue = [(0, source)]
        while queue:
            value, node = heappop(queue)
            if distance[node] != value:
                continue
            for index, (target, _, capacity, cost) in enumerate(graph[node]):
                if not capacity:
                    continue
                proposed = value + cost + potential[node] - potential[target]
                if distance[target] is None or proposed < distance[target]:
                    distance[target] = proposed
                    previous[target] = (node, index)
                    heappush(queue, (proposed, target))
        if distance[sink] is None or distance[sink] + potential[sink] - potential[source] >= 0:
            break
        for node, value in enumerate(distance):
            if value is not None:
                potential[node] += value
        node = sink
        while node != source:
            parent, index = previous[node]
            arc = graph[parent][index]
            arc[2] -= 1
            graph[node][arc[1]][2] += 1
            node = parent
    return [edge for arc, edge in pair_arcs if arc[2] == 0]
