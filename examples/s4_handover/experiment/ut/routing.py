import os
"""Map every terminal's leased pool onto its own anchor's label path."""
from types import MappingProxyType

from skyseed.pc.network import ForwardingRule, GroundStationZoneRoutingModel, RouteDestination


def zone_candidates(associations, uts):
    """Nearest-GS zone candidates plus every UT anchor, preserving order."""
    merged = {zone: list(grounds) for zone, grounds in associations.items()}
    for ut in uts:
        zone = ut.get("zone")
        anchor = ut.get("anchor_gs")
        if not anchor or zone not in merged:
            continue
        if anchor not in merged[zone]:
            merged[zone].append(anchor)
    return merged


class TerminalRoutingModel(GroundStationZoneRoutingModel):
    def _prepare_scene(self, scene):
        """Lock associations before the base model builds its demand graph."""
        super()._prepare_scene(scene)
        experiment = scene.data["experiment"]
        uts = experiment.get("uts") or [{
            "zone": experiment["zone"], "anchor_gs": experiment.get("anchor_gs")}]
        if os.environ.get("SKYSEED_MULTI_GS") == "1":
            # P5-1 decision C: keep each UT's bootstrap anchor and widen the
            # zone to the nearest-GS candidates plus that anchor (3 or 4 GSs).
            merged = zone_candidates(self._associations, uts)
            self._associations = MappingProxyType(
                {zone: tuple(grounds) for zone, grounds in merged.items()})
        else:
            locked = dict(self._associations)
            terminal_anchors = {}
            require_distinct = experiment.get("require_distinct_anchors", True)
            for ut in uts:
                anchor = ut.get("anchor_gs")
                zone = ut["zone"]
                if not anchor:
                    continue
                previous = terminal_anchors.get(zone)
                if require_distinct and previous and previous != anchor:
                    raise ValueError(
                        "Zone {} is shared by two UTs with different anchors: {} vs {}".format(
                            zone, previous, anchor))
                terminal_anchors[zone] = anchor
            # UTs are terminals, not the zone's nearest-GS base association.
            # Their chosen anchor replaces the base entry; only a second UT in
            # the same zone with another anchor is an actual conflict.
            locked.update({zone: (anchor,) for zone, anchor in terminal_anchors.items()})
            self._associations = MappingProxyType(locked)
        # Services behind the anchoring GS that the labelled data plane must
        # carry: the terminal's echo server and the GS control address.  Both
        # live on the GS access network (10.150.<index>.0/24).
        stations = [node.node_id for node in scene.get_ground_stations()]
        prefixes = {}
        for ut in uts:
            anchor = ut.get("anchor_gs")
            if not anchor or anchor not in stations:
                continue
            index = stations.index(anchor)
            prefixes["10.150.{}.10/32".format(index)] = anchor
            prefixes["10.150.{}.254/32".format(index)] = anchor
        self.destination_prefixes = tuple(prefixes.items())

    def ground_station_associations(self, scene):
        """The anchor chosen at bootstrap is permanent for each UT zone."""
        self._prepare_scene(scene)
        return self._associations

    def compute_routes(self, scene, timestamp, link_plans):
        tables = super().compute_routes(scene, timestamp, link_plans)
        experiment = scene.data["experiment"]
        uts = experiment.get("uts")
        if uts:
            slash32 = os.environ.get("SKYSEED_ADDRESS_MODE") == "slash32"
            entries = [(ut.get("anchor_gs"), ut["zone"],
                        (ut.get("service_address", "192.0.2.10") + "/32") if slash32
                        else (ut.get("pool") or (ut.get("service_address", "192.0.2.10") + "/32")))
                       for ut in uts]
        else:
            # Legacy single-UT scene: classify the one pool at every associated
            # ground station, matching the pre-multi-UT contract.
            zone = experiment["zone"]
            prefix = experiment.get("ut_pool") or (experiment["ut_address"] + "/32")
            entries = [(ground, zone, prefix)
                       for ground in self.ground_station_associations(scene).get(zone, ())]
        for anchor, zone_id, prefix in entries:
            if not anchor:
                continue
            zone = RouteDestination("endpoint", zone_id)
            terminal = RouteDestination("prefix", prefix)
            rules = tables.get(anchor, ())
            for rule in rules:
                if rule.destination != zone or rule.action != "push":
                    continue
                ingress = ForwardingRule(terminal, "push", rule.exit,
                                         outgoing_label=rule.outgoing_label)
                tables[anchor] = (*rules, ingress)
                break
            # A forced bootstrap feeder is activated a few seconds into the
            # first batch; before that the anchor has no path for this zone.
            # Later batches add the prefix rule once the path exists.
        return tables
