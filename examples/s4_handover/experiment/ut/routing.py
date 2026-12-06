"""Map the terminal's whole address pool onto its existing GZ label path.

The terminal does not own a fixed address: the anchor GS leases one from
``ut_pool`` at registration.  Plans therefore classify the *prefix* at the GS
ingress, so whichever address is leased, the label path is already in place.
"""
from skyseed.pc.network import ForwardingRule, GroundStationZoneRoutingModel, RouteDestination


class TerminalRoutingModel(GroundStationZoneRoutingModel):
    def ground_station_associations(self, scene):
        """The anchor chosen at bootstrap is permanent: never re-derive it.

        The base model ranks every GS and leaves the choice to the current
        geometry.  An anchored zone instead keeps the one site that was reachable
        from the terminal's first serving satellite, for the whole run.
        """
        base = super().ground_station_associations(scene)
        experiment = scene.data["experiment"]
        anchor = experiment.get("anchor_gs")
        if not anchor:
            return base
        zone = experiment["zone"]
        if anchor not in base.get(zone, ()):
            return base
        locked = dict(base)
        locked[zone] = (anchor,)
        return locked

    def compute_routes(self, scene, timestamp, link_plans):
        tables = super().compute_routes(scene, timestamp, link_plans)
        experiment = scene.data["experiment"]
        zone = RouteDestination("endpoint", experiment["zone"])
        # One classification for the whole leased pool (defaults to the single
        # static address for scenarios that do not lease).
        prefix = experiment.get("ut_pool") or (experiment["ut_address"] + "/32")
        terminal = RouteDestination("prefix", prefix)
        for ground in self.ground_station_associations(scene)[experiment["zone"]]:
            rules = tables.get(ground, ())
            for rule in rules:
                if rule.destination != zone or rule.action != "push":
                    continue
                # Only classify the original packet at this edge. The same
                # downstream labels carry it unchanged through the network.
                ingress = ForwardingRule(terminal, "push", rule.exit,
                                         outgoing_label=rule.outgoing_label)
                tables[ground] = (*rules, ingress)
                break
        return tables
