"""Connection selection contract and the retain-first reference policy."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol, Sequence

import numpy as np

from skyseed.scene import Scene
from ..physical.earth_geometry import ground_up
from ..physical.link_candidate_model import GeometricCandidateModel, MIN_GROUND_ELEVATION_DEG
from ..physical.position_model import CircularOrbitPositionModel, SGP4PositionModel
from .link_values import ConnectionCandidate
from .ground_allocation import allocate_ground_links

if TYPE_CHECKING:
    from .link_layer import LinkLayer


class LinkSelectionModel(Protocol):
    layer: "LinkLayer"  # Bound by the layer after construction.

    def select_links(
        self, scene: Scene, timestamp: datetime, candidates: Sequence[ConnectionCandidate]
    ) -> Sequence[ConnectionCandidate]: ...


def _bridge_orbit_pairs(scene):
    """One plane pair per rank across each neighbouring populated shell."""
    occupied = {sat.orbit.group_id for sat in scene.get_satellites() if sat.orbit is not None}
    by_shell = defaultdict(list)
    by_constellation = defaultdict(list)
    for group in scene.groups:
        if group.kind == "orbit" and group.group_id in occupied:
            by_shell[group.shell.group_id].append(group)
    for group in scene.groups:
        if group.group_id in by_shell:
            by_constellation[group.constellation.group_id].append(group)
    pairs = set()
    for shells in by_constellation.values():
        shells.sort(key=lambda shell: (shell.altitude_m, shell.group_id))
        for lower, upper in zip(shells, shells[1:]):
            left, right = (sorted(by_shell[shell.group_id], key=lambda p: (p.raan_deg, p.group_id))
                           for shell in (lower, upper))
            count = min(len(left), len(right))
            for rank in range(count):
                # Match centres of equal rank intervals when plane counts differ.
                a = left[(2 * rank + 1) * len(left) // (2 * count)]
                b = right[(2 * rank + 1) * len(right) // (2 * count)]
                pairs.add(tuple(sorted((a.group_id, b.group_id))))
    return pairs


class RetainFirstLinkSelectionModel:
    """Retain feasible incumbents, then fill ISL and GS capacity.

    Default ISLs require Scene orbit organization: two same-plane slots and
    two lateral slots shared by shell bridges and adjacent planes. TLE-only nodes need a custom ISL selection policy.
    The default ground budget is twelve simultaneous links per site; satellite
    GS capacity is unlimited unless configured. Both limits belong to this model.
    """
    def __init__(self, *, same_plane_limit=2, adjacent_plane_limit=2,
                 ground_station_limit=12, satellite_ground_limit=None):
        for name, value in (("same_plane_limit", same_plane_limit),
                            ("adjacent_plane_limit", adjacent_plane_limit),
                            ("ground_station_limit", ground_station_limit),
                            ("satellite_ground_limit", satellite_ground_limit)):
            if value is None and name == "satellite_ground_limit":
                continue
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        self.same_plane_limit = same_plane_limit
        self.adjacent_plane_limit = adjacent_plane_limit
        self.ground_station_limit = ground_station_limit
        self.satellite_ground_limit = satellite_ground_limit
        self._organization = None

    def _prepare(self, scene):
        # Entity membership is fixed; adding nodes changes this small signature.
        signature = (scene, len(scene.nodes), len(scene.groups))
        if self._organization == signature:
            return
        self._nodes = {node.node_id: node for node in scene.nodes}
        shells = {}
        for group in scene.groups:
            if group.kind == "orbit":
                shells.setdefault(group.shell.group_id, []).append(group)
        self._shell_by_satellite = {node.node_id: node.orbit.shell.group_id for node in scene.get_satellites()
                                   if node.orbit is not None}
        self._ground_up = {n.node_id: ground_up(n.latitude_deg, n.longitude_deg) for n in scene.get_ground_stations()}
        self._multiple_shells = len(set(self._shell_by_satellite.values())) > 1
        self._bridge_pairs = _bridge_orbit_pairs(scene)
        self._adjacent = set()
        for orbits in shells.values():
            orbits.sort(key=lambda orbit: (orbit.raan_deg, orbit.group_id))
            if len(orbits) < 2:
                continue
            for index, orbit in enumerate(orbits):
                other = orbits[(index + 1) % len(orbits)]
                self._adjacent.add(frozenset((orbit.group_id, other.group_id)))
        self._organization = signature

    def _kind(self, candidate):
        first, second = (self._nodes[node] for node in candidate.endpoints)
        if first.kind != second.kind:
            return "ground"
        if first.kind != "satellite" or first.orbit is None or second.orbit is None:
            return None
        if first.orbit is second.orbit:
            return "same"
        if frozenset((first.orbit.group_id, second.orbit.group_id)) in self._adjacent:
            return "adjacent"
        if tuple(sorted((first.orbit.group_id, second.orbit.group_id))) in self._bridge_pairs:
            return "bridge"
        return None

    def _forecast_ground_links(self, edges, timestamp):
        """Update elevation scores and identify passes below the service limits in 60 s."""
        short_contacts = set()
        physical = self.layer.physical
        if type(physical.candidate_model) is not GeometricCandidateModel:
            return short_contacts
        source = {CircularOrbitPositionModel: "circular-orbit/v1",
                  SGP4PositionModel: "sgp4-tle/v1"}.get(type(physical.position_model))
        if source is None:
            return short_contacts
        eligible = []
        ids = set()
        for i, (ground, sat, _, candidate) in enumerate(edges):
            node = self._nodes[sat]
            kind = "circular-orbit/v1" if node.orbit is not None else node.position_source.kind
            if kind == source and candidate.reports[ground].elevation_deg is not None:
                eligible.append(i)
                ids.update((ground, sat))
        if not eligible:
            return short_contacts
        positions = physical.snapshot_at(timestamp + timedelta(seconds=60), sorted(ids))
        grounds = [edges[i][0] for i in eligible]
        rays = np.array([positions[edges[i][1]].position_m for i in eligible]) - np.array(
            [positions[g].position_m for g in grounds])
        distances = np.linalg.norm(rays, axis=1)
        sine = np.einsum("ij,ij->i", rays, [self._ground_up[g] for g in grounds]) / distances
        elevations = np.degrees(np.arcsin(np.clip(sine, -1, 1)))
        short = elevations < MIN_GROUND_ELEVATION_DEG
        if physical.candidate_model.max_ground_distance_m is not None:
            short |= distances > physical.candidate_model.max_ground_distance_m
        for idx, elevation, ends_soon in zip(eligible, elevations, short, strict=True):
            g, sat, _, candidate = edges[idx]
            edges[idx] = (g, sat, float(elevation), candidate)
            if ends_soon:
                short_contacts.add((g, sat))
        return short_contacts

    def select_links(self, scene, timestamp, candidates):
        self._prepare(scene)
        feasible = {}
        kinds = {}
        for candidate in candidates:
            if candidate.bidirectional:
                kind = self._kind(candidate)
                if kind is not None:
                    feasible[candidate.id] = candidate
                    kinds[candidate.id] = kind
        selected = []
        selected_ids = set()
        used = Counter()
        bridged = set()

        def limit(node_id, kind):
            if kind == "same":
                return self.same_plane_limit
            if kind == "adjacent":
                return self.adjacent_plane_limit
            if self._nodes[node_id].kind == "ground_station":
                return self.ground_station_limit
            return self.satellite_ground_limit

        def adopt(candidate):
            kind = kinds[candidate.id]
            if kind == "bridge":
                pair = tuple(sorted(self._nodes[node].orbit.group_id for node in candidate.endpoints))
                if pair in bridged:
                    return False
                kind = "adjacent"  # Each bridge consumes one lateral port at each end.
            for node_id in candidate.endpoints:
                capacity = limit(node_id, kind)
                if capacity is not None and used[node_id, kind] >= capacity:
                    return False
            if kinds[candidate.id] == "bridge":
                bridged.add(pair)
            selected.append(candidate)
            selected_ids.add(candidate.id)
            for node_id in candidate.endpoints:
                used[node_id, kind] += 1
            return True

        incumbents = [identity for identity in self.layer.selected_links if identity in feasible]
        for identity in incumbents:
            if kinds[identity] == "bridge":
                adopt(feasible[identity])

        distances = {}
        missing = []
        for identity, candidate in feasible.items():
            if identity in self.layer.selected_links or kinds[identity] == "ground":
                continue
            values = [report.distance_m for report in candidate.reports.values()
                      if report.distance_m is not None]
            if values:
                distances[identity] = min(values)
            else:
                missing.append(candidate)
        if missing:
            from math import dist
            node_ids = {node for candidate in missing for node in candidate.endpoints}
            snapshot = self.layer.physical.snapshot_at(timestamp, sorted(node_ids))
            for candidate in missing:
                first, second = candidate.endpoints
                distances[candidate.id] = dist(snapshot[first].position_m, snapshot[second].position_m)
        ordered = sorted(distances, key=lambda identity: (distances[identity], identity))
        for identity in ordered:
            if kinds[identity] == "bridge":
                adopt(feasible[identity])
        for identity in incumbents:
            if kinds[identity] != "bridge":
                adopt(feasible[identity])
        for identity in ordered:
            if kinds[identity] != "bridge":
                adopt(feasible[identity])

        ground_capacity = {}
        satellite_capacity = {}
        edges = []
        for identity, candidate in feasible.items():
            if kinds[identity] != "ground" or identity in selected_ids:
                continue
            ground, satellite = candidate.endpoints
            if self._nodes[ground].kind == "satellite":
                ground, satellite = satellite, ground
            ground_left = self.ground_station_limit - used[ground, "ground"]
            satellite_left = len(feasible)
            if self.satellite_ground_limit is not None:
                satellite_left = self.satellite_ground_limit - used[satellite, "ground"]
            if ground_left <= 0 or satellite_left <= 0:
                continue
            ground_capacity[ground] = ground_left
            satellite_capacity[satellite] = satellite_left
            elevation = candidate.reports[ground].elevation_deg
            if elevation is not None and not -90 <= elevation <= 90:
                raise ValueError(f"connection {identity}: elevation must be between -90 and 90 degrees")
            # Unknown elevation supplies no preference, not a fabricated value
            # in the physical report. Coverage and capacity still apply.
            quality = -90 if elevation is None else elevation
            edges.append((ground, satellite, quality, candidate))
        covered = {node for (node, kind), count in used.items() if kind == "ground" and count}
        ungrounded = {}
        if self._multiple_shells:
            grounded = {self._shell_by_satellite[node] for node in covered if node in self._shell_by_satellite}
            ungrounded = {sat: shell for sat in satellite_capacity
                          if (shell := self._shell_by_satellite.get(sat)) is not None and shell not in grounded}
        short_contacts = self._forecast_ground_links(edges, timestamp)
        selected.extend(allocate_ground_links(
            edges, ground_capacity, satellite_capacity, covered, covered,
            ungrounded_shell_by_satellite=ungrounded, short_contacts=short_contacts))
        return tuple(selected)
