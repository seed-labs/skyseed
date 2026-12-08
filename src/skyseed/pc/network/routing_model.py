"""Routing contract and GZ's ground-rooted path and downstream label computation."""
from collections import deque
from dataclasses import dataclass
from math import cos, radians, sin
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping, Protocol, Sequence

from skyseed.scene import Scene
from ..link import LinkPlan
from .forwarding_rules import ForwardingRule, LogicalExit, RouteDestination

if TYPE_CHECKING:
    from .network_layer import NetworkLayer


class RoutingModel(Protocol):
    layer: "NetworkLayer"

    def compute_routes(self, scene: Scene, timestamp, link_plans: Sequence[LinkPlan]
                       ) -> Mapping[str, Sequence[ForwardingRule]]: ...


@dataclass(frozen=True, slots=True)
class GZRouteEvaluation:
    timestamp: object
    assignments: Mapping
    associations: Mapping
    paths: Mapping  # (source node, RouteDestination) -> node tuple or None


@dataclass(frozen=True, slots=True, eq=False)
class _SatelliteComponent:
    """Identity changes with the directed satellite topology of this component."""
    reciprocal: bool


class GroundStationZoneRoutingModel:
    """Minimum hops, GS endpoints only, locally assigned downstream labels.

    label_forwarding=False emits destination/exit rules for IP-oriented
    compilation. The algorithm and logical destinations are otherwise shared.
    """
    def __init__(self, *, ground_stations_per_zone=1, label_forwarding=True, observer=None):
        if type(ground_stations_per_zone) is not int or ground_stations_per_zone < 1:
            raise ValueError("ground_stations_per_zone must be a positive integer")
        self.ground_stations_per_zone = ground_stations_per_zone
        self.label_forwarding = label_forwarding
        self.observer = observer
        self._scene = None
        self._labels = {}
        self._next_label = {}
        self._trees = {}
        self._component_signatures = {}

    def label_bindings(self):
        """Node-local incoming bindings; retained numbers are never reassigned."""
        return MappingProxyType(dict(self._labels))

    def ground_station_associations(self, scene):
        """Ordered nearest GS identities per Zone, independent of current paths."""
        self._prepare_scene(scene)
        return self._associations

    def _label(self, node, destination):
        key = (node, destination)
        if key not in self._labels:
            label = self._next_label.get(node, 16)
            if label >= 2**20:
                raise ValueError(f"incoming label space exhausted at {node!r}")
            self._labels[key] = label
            self._next_label[node] = label + 1
        return self._labels[key]

    def _prepare_scene(self, scene):
        if self._scene is scene:
            return
        self._trees.clear()
        self._component_signatures.clear()
        self._satellites = {node.node_id for node in scene.get_satellites()}
        self._grounds = {node.node_id: node for node in scene.get_ground_stations()}
        associations = {}
        for zone in scene.get_endpoints("geographic-zone/v1"):
            latitude, longitude = radians(zone.data["latitude_deg"]), radians(zone.data["longitude_deg"])
            def distance_key(node):
                other_latitude = radians(node.latitude_deg)
                other_longitude = radians(node.longitude_deg)
                cosine = sin(latitude) * sin(other_latitude)
                cosine += cos(latitude) * cos(other_latitude) * cos(longitude - other_longitude)
                return (-cosine, node.node_id)
            closest = sorted(self._grounds.values(), key=distance_key)[:self.ground_stations_per_zone]
            associations[zone.endpoint_id] = tuple(node.node_id for node in closest)
        self._associations = MappingProxyType(associations)
        self._scene = scene

    def _graph(self, links):
        forward = {node: [] for node in self._satellites | self._grounds.keys()}
        reverse = {node: [] for node in forward}
        one_way_satellites = set()
        for link in links.values():
            if not link.candidate.bidirectional:
                first, second = link.candidate.endpoints
                if first in self._satellites and second in self._satellites:
                    one_way_satellites.add(first)
            for source, report in link.candidate.reports.items():
                peer = report.peer_id
                if source not in self._satellites and peer not in self._satellites:
                    continue
                forward[source].append(peer)
                reverse[peer].append(source)
        forward = {node: tuple(sorted(peers)) for node, peers in forward.items()}
        reverse = {node: tuple(sorted(peers)) for node, peers in reverse.items()}
        # Component tokens cover directed satellite edges. Each GS tree tracks
        # its own access edges separately; GSs cannot act as relays.
        components, signatures = {}, {}
        for node in sorted(self._satellites):
            if node in components:
                continue
            pending, members = [node], {node}
            while pending:
                current = pending.pop()
                for peer in forward[current] + reverse[current]:
                    if peer in self._satellites and peer not in members:
                        members.add(peer)
                        pending.append(peer)
            signature = tuple((member, tuple(peer for peer in forward[member] if peer in self._satellites))
                              for member in sorted(members))
            old = self._component_signatures.get(node)
            token = (old[1] if old is not None and old[0] == signature
                     else _SatelliteComponent(members.isdisjoint(one_way_satellites)))
            signatures[node] = (signature, token)
            for member in members:
                components[member] = token
        self._component_signatures = signatures
        return forward, reverse, components

    def _ground_tree(self, ground, outbound, forward, reverse, components):
        # Outbound BFS discovers the lexicographically first shortest path from
        # the GS. Inbound BFS measures distance to it; ties must be resolved in
        # forwarding order, which can differ from reversing the outbound path.
        adjacency = forward if outbound else reverse
        roots = adjacency[ground]
        attached = frozenset(components[node] for node in roots)
        dependency = (roots, attached)
        key = (ground, outbound)
        old = self._trees.get(key)
        if old is not None and old[0] == dependency:
            return old[1]
        shared = (forward[ground] == reverse[ground]
                  and all(component.reciprocal for component in attached))
        distances = {ground: 0}
        steps = {}
        queue = deque([ground])
        while queue:
            current = queue.popleft()
            for peer in adjacency[current]:
                if peer in self._satellites and peer not in distances:
                    distances[peer] = distances[current] + 1
                    steps[peer] = current
                    queue.append(peer)
        if outbound or shared:
            self._trees[ground, True] = (dependency, steps)
        if not outbound or shared:
            # Even with shared distances the two forwarding-order tie breaks
            # can select different paths. Derive the return step independently.
            inward = {} if shared else steps
            for node in steps:
                closer = distances[node] - 1
                for peer in forward[node]:
                    if distances.get(peer) == closer:
                        inward[node] = peer
                        break
            self._trees[ground, False] = (dependency, inward)
        return self._trees[key][1]

    def compute_routes(self, scene, timestamp, link_plans):
        self._prepare_scene(scene)
        assignments = self.layer.service_assignments_at(timestamp)
        links = self.layer.link_state_at(timestamp, link_plans)
        forward, reverse, components = self._graph(links)
        demands = {}
        paths = {}
        for endpoint, grounds in self._associations.items():
            serving = assignments.get(endpoint)
            destination = RouteDestination("endpoint", endpoint)
            if serving is None:
                for ground in grounds:
                    paths[(ground, destination)] = None
                continue
            demands[destination] = (serving, set(grounds))
            for ground in grounds:
                ground_destination = RouteDestination("node", ground)
                demands.setdefault(ground_destination, (ground, set()))[1].add(serving)
        tables = {}
        snapshot_trees = {}
        for destination, (target, sources) in demands.items():
            outbound = target in self._satellites
            distances = {}
            next_hops = {}
            receivers = set()
            for source in sorted(sources):
                ground, satellite = (source, target) if outbound else (target, source)
                key = (ground, outbound)
                if key not in snapshot_trees:
                    snapshot_trees[key] = self._ground_tree(ground, outbound, forward, reverse, components)
                steps = snapshot_trees[key]
                if satellite not in steps:
                    paths[(source, destination)] = None
                    continue
                path = [satellite]
                while path[-1] != ground:
                    path.append(steps[path[-1]])
                if outbound:
                    path.reverse()
                paths[(source, destination)] = tuple(path)
                receivers.update(path[1:])
                distances[target] = 0
                for index, (node, peer) in enumerate(zip(path, path[1:])):
                    distances[node] = len(path) - index - 1
                    next_hops[node] = peer
            # Egress first: its local binding becomes its predecessors' outgoing
            # label. Continue upstream in increasing distance, sharing branches.
            for node in sorted(distances, key=lambda node: (distances[node], node)):
                table = tables.setdefault(node, {})
                exit = None if node == target else LogicalExit((node, next_hops[node]), node)
                if self.label_forwarding:
                    downstream = None if exit is None else self._labels[(exit.peer, destination)]
                    if node in receivers:
                        incoming = self._label(node, destination)
                        if exit is None:
                            rule = ForwardingRule(destination, "pop_deliver", incoming_label=incoming)
                        else:
                            rule = ForwardingRule(destination, "swap", exit, incoming, downstream)
                        table[rule.key] = rule
                    if node in sources:
                        if exit is None:
                            ingress = ForwardingRule(destination, "deliver")
                        else:
                            ingress = ForwardingRule(destination, "push", exit,
                                                     outgoing_label=downstream)
                        table[ingress.key] = ingress
                else:
                    rule = ForwardingRule(destination, "deliver" if exit is None else "forward", exit)
                    table[rule.key] = rule
        self._trees = {key: tree for key, tree in self._trees.items() if key in snapshot_trees}
        if self.observer is not None:
            self.observer(GZRouteEvaluation(timestamp, assignments, self._associations,
                                            MappingProxyType(paths)))
        return {node: tuple(table.values()) for node, table in tables.items()}
