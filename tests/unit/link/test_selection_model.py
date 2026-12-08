from collections import Counter
from itertools import combinations
from datetime import timedelta
import numpy as np

from skyseed import Scene
from skyseed.scene import ScenePositionSource
from skyseed.pc.physical import PhysicalLayer, LinkCandidate
from skyseed.pc.link import ConnectionCandidate, LinkLayer, RetainFirstLinkSelectionModel
from skyseed.pc.link.ground_allocation import allocate_ground_links


def candidate(first, second, *, distance=1000, elevation=30, mutual=True):
    reports = {first: LinkCandidate(first, second, distance_m=distance, elevation_deg=elevation)}
    if mutual:
        reports[second] = LinkCandidate(second, first, distance_m=distance, elevation_deg=elevation)
    return ConnectionCandidate((first, second), reports)


def test_default_requires_mutual_reports_and_reserves_pending_capacity(epoch):
    scene = Scene()
    for satellite in ('a', 'b'):
        scene.create_satellite(satellite, position=ScenePositionSource('test/input', {}))
    scene.create_ground_station('g', latitude_deg=0, longitude_deg=0)
    layer = LinkLayer(PhysicalLayer(scene))
    layer.set_selection_hook(RetainFirstLinkSelectionModel, model_options={'ground_station_limit': 1})
    first = candidate('g', 'a', elevation=10)
    one_way = candidate('g', 'b', elevation=80, mutual=False)
    selected = layer.selection_model.select_links(scene, epoch, (first, one_way))
    assert selected == (first,)
    # Adopt a selection without making it operational: preparation still reserves it.
    from skyseed.pc.link import LinkConfiguration, LinkProperties
    layer.adopt_selection([LinkConfiguration(first, LinkProperties(first.id, 1e6, 0.01))])
    better = candidate('g', 'b', elevation=80)
    assert layer.selection_model.select_links(scene, epoch + timedelta(seconds=5), (first, better)) == (first,)
    assert layer.selection_model.select_links(scene, epoch + timedelta(seconds=10), (better,)) == (better,)


def test_same_and_adjacent_plane_budgets_use_scene_organization(epoch):
    scene = Scene()
    scene.create_constellation('c', planes=4, satellites_per_plane=4,
                               altitude_km=550, inclination_deg=53, epoch=epoch)
    layer = LinkLayer(PhysicalLayer(scene))
    nodes = scene.nodes
    candidates = tuple(candidate(first.node_id, second.node_id,
                                 distance=100 + index)
                       for index, (first, second) in enumerate(combinations(nodes, 2)))
    selected = layer.selection_model.select_links(scene, epoch, candidates)
    used = Counter()
    orbits = sorted((group for group in scene.groups if group.kind == 'orbit'), key=lambda orbit: orbit.raan_deg)
    adjacent = {frozenset((orbit.group_id, orbits[(index + 1) % 4].group_id))
                for index, orbit in enumerate(orbits)}
    for link in selected:
        first, second = [scene.get_node(node) for node in link.id]
        kind = 'same' if first.orbit is second.orbit else 'adjacent'
        if kind == 'adjacent':
            assert frozenset((first.orbit.group_id, second.orbit.group_id)) in adjacent
        for node in link.id:
            used[node, kind] += 1
    assert selected and max(used.values()) <= 2


def test_ground_allocator_matches_exhaustive_lexicographic_optimum():
    rng = np.random.default_rng(810)
    all_pairs = [(ground, satellite) for ground in ('g0', 'g1', 'g2') for satellite in ('s0', 's1', 's2')]
    for _ in range(25):
        edges = [(ground, satellite, int(rng.integers(0, 91)), (ground, satellite))
                 for ground, satellite in all_pairs if rng.random() < 0.65]
        ground_capacity = {node: int(rng.integers(1, 3)) for node in ('g0', 'g1', 'g2')}
        satellite_capacity = {node: int(rng.integers(1, 3)) for node in ('s0', 's1', 's2')}
        covered_ground = {'g0'} if rng.random() < 0.5 else set()
        covered_satellites = {'s0'} if rng.random() < 0.5 else set()
        quality = {edge[3]: edge[2] for edge in edges}

        def score(pairs):
            return (len({g for g, s in pairs} - covered_ground),
                    len({s for g, s in pairs} - covered_satellites),
                    len(pairs), sum(quality[pair] for pair in pairs))

        expected = (0, 0, 0, 0)
        for bits in range(1 << len(edges)):
            chosen = [edge[3] for index, edge in enumerate(edges) if bits & (1 << index)]
            ground_used = Counter(g for g, s in chosen)
            satellite_used = Counter(s for g, s in chosen)
            if (all(count <= ground_capacity[node] for node, count in ground_used.items())
                    and all(count <= satellite_capacity[node] for node, count in satellite_used.items())):
                expected = max(expected, score(chosen))
        selected = allocate_ground_links(edges, ground_capacity, satellite_capacity,
                                         covered_ground, covered_satellites)
        assert score(selected) == expected


def test_ground_coverage_requires_reassignment_not_greedy_elevation():
    edges = [('g1', 's1', 89, ('g1', 's1')), ('g1', 's2', 10, ('g1', 's2')),
             ('g2', 's1', 80, ('g2', 's1'))]
    chosen = allocate_ground_links(edges, {'g1': 1, 'g2': 1}, {'s1': 1, 's2': 1}, set(), set())
    assert set(chosen) == {('g1', 's2'), ('g2', 's1')}


def test_bridges_share_lateral_ports_and_replace_only_on_contact_loss(epoch):
    from skyseed.pc.link import LinkConfiguration, LinkProperties
    scene = Scene()
    scene.create_constellation("constellation")
    for shell, height, planes in (("low", 360, ("a", "b")), ("mid", 525, ("c", "d")), ("high", 530, ("e", "f"))):
        scene.create_shell(shell, constellation="constellation", altitude_km=height, inclination_deg=53, epoch=epoch)
        for rank, plane in enumerate(planes):
            scene.create_orbit(plane, shell=shell, raan_deg=rank*180)
            for index in range(2):
                scene.create_satellite(plane + str(index), orbit=plane, mean_anomaly_deg=index*180)
    layer = LinkLayer(PhysicalLayer(scene))
    model = layer.selection_model
    assert model.ground_station_limit == 12
    old = candidate("a0", "c0", distance=100)
    new = candidate("a1", "c1", distance=20)
    lateral = candidate("c0", "d0", distance=5)
    upper = candidate("c0", "e0", distance=20)
    skip_shell = candidate("a0", "e0", distance=1)
    fixed = candidate("c0", "c1", distance=50)
    initial = model.select_links(scene, epoch, [old, lateral, fixed])
    assert set(edge.id for edge in initial) == {old.id, lateral.id, fixed.id}
    layer.adopt_selection([LinkConfiguration(e, LinkProperties(e.id, 1e6, 0.01)) for e in initial])
    current = [old, new, lateral, upper, skip_shell, fixed]
    selected = model.select_links(scene, epoch, current)
    assert {edge.id for edge in selected} == {old.id, upper.id, fixed.id}
    after_loss = model.select_links(scene, epoch, [edge for edge in current if edge is not old])
    assert {edge.id for edge in after_loss} == {new.id, upper.id, fixed.id, lateral.id}


def test_disconnected_stations_preserve_the_original_choice_at_equal_cost():
    values = [("a", "7", 21), ("c", "2", 20), ("c", "6", 20), ("c", "8", 20),
              ("d", "2", 21), ("x", "7", 21), ("z", "4", 21), ("z", "6", 21)]
    edges = [(g, s, quality, (g, s)) for g, s, quality in reversed(values)]
    ground_caps = {"a": 2, "c": 2, "d": 1, "x": 1, "z": 2}
    sat_caps = {"2": 2, "4": 1, "6": 2, "7": 2, "8": 1}
    selected = allocate_ground_links(edges, ground_caps, sat_caps, {"x", "c"}, {"8"})
    assert selected == (("a", "7"), ("c", "2"), ("c", "6"), ("d", "2"), ("x", "7"),
                        ("z", "4"), ("z", "6"))


def test_shell_reward_is_global_and_only_applies_to_free_slots():
    from skyseed.pc.link.ground_allocation import allocate_ground_links
    # Both stations can cover the sparse shell. Prefer its higher elevation
    # opportunity at g2 while retaining a high-elevation ordinary link at g1.
    values = [("g1", "a", 80), ("g1", "b", 30), ("g2", "c", 75), ("g2", "d", 70)]
    edges = [(g, s, e, (g, s)) for g, s, e in values]
    caps = dict.fromkeys(("g1", "g2"), 1)
    sats = dict.fromkeys("abcd", 1)
    shells = {"a": "dense", "b": "sparse", "c": "dense", "d": "sparse"}
    assert allocate_ground_links(edges, caps, sats, set(), set(), ungrounded_shell_by_satellite=shells) == (
        ("g1", "a"), ("g2", "d"))
    # A retained link elsewhere already covers sparse, so elevation wins for both.
    assert allocate_ground_links(edges, caps, sats, set(), set(),
                                 ungrounded_shell_by_satellite={"a": "dense", "c": "dense"}) == (
        ("g1", "a"), ("g2", "c"))
    # Reward cannot sacrifice distinct satellites or a station's only connection.
    shared = [("g1", "a", 80, "high"), ("g1", "b", 30, "low"), ("g2", "b", 29, "only")]
    assert allocate_ground_links(shared, caps, {"a": 1, "b": 2}, set(), set(),
                                 ungrounded_shell_by_satellite={"b": "sparse"}) == ("high", "only")


def test_new_gateway_slot_prefers_rising_pass_and_keeps_the_selected_link(epoch, monkeypatch):
    from types import SimpleNamespace
    scene = Scene()
    scene.create_constellation('c')
    scene.create_shell('s', constellation='c', altitude_km=550, inclination_deg=53, epoch=epoch)
    scene.create_orbit('o', shell='s', raan_deg=0)
    for phase, name in enumerate(('falling', 'rising')):
        scene.create_satellite(name, orbit='o', mean_anomaly_deg=phase)
    scene.create_ground_station('g', latitude_deg=0, longitude_deg=0)
    physical = PhysicalLayer(scene)
    layer = LinkLayer(physical)
    layer.set_selection_hook(RetainFirstLinkSelectionModel, model_options={'ground_station_limit': 1})
    calls = []
    def future(timestamp, ids):
        calls.append((timestamp, set(ids)))
        return {n: SimpleNamespace(position_m=xyz) for n, xyz in
                {'g': (1,0,0), 'falling': (1,1,0), 'rising': (2,0,0)}.items()}
    monkeypatch.setattr(physical, 'snapshot_at', future)
    falling = candidate('g', 'falling', elevation=70)
    rising = candidate('g', 'rising', elevation=40)
    assert layer.selection_model.select_links(scene, epoch, (falling,rising)) == (rising,)
    from skyseed.pc.link import LinkConfiguration, LinkProperties
    layer.adopt_selection([LinkConfiguration(rising, LinkProperties(rising.id, 1e6, .01))])
    assert layer.selection_model.select_links(scene, epoch + timedelta(seconds=5), (falling,rising)) == (rising,)
    assert calls == [(epoch + timedelta(seconds=60), {'g', 'falling', 'rising'})]


def test_short_contact_preference_respects_fill_and_shared_satellite_coverage():
    # At two sites the largest summed elevation would leave g2 with a pass
    # below the service limit next minute. Both assignments fill both stations.
    edges = [("g1", "a", 89, "1a"), ("g1", "b", 26, "1b"),
             ("g2", "a", 26, "2a"), ("g2", "b", 24, "2b")]
    caps = {"g1": 1, "g2": 1}
    sats = {"a": 1, "b": 1}
    assert allocate_ground_links(edges, caps, sats, set(), set()) == ("1a", "2b")
    short = {("g2", "b")}
    assert allocate_ground_links(edges, caps, sats, set(), set(), short_contacts=short) == ("1b", "2a")
    # Only the short pass can fill g2 and ground the second satellite.
    assert allocate_ground_links([edges[0], edges[3]], caps, sats, set(), set(),
                                 short_contacts=short) == ("1a", "2b")
