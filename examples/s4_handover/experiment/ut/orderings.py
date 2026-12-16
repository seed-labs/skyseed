"""Destination-prefix orderings for the per-destination GS selection.

For each zone the ordering is derived from:

* the zone's candidate GSs (P5-1: nearest-GS base plus every UT anchor),
* the static destination table (V13/V14: prefix -> GS host + latency),
* the current ISL reachability of the serving satellite at each sample time.

The result maps a destination prefix to the ordered list of GSs that are both
zone candidates and currently reachable.  The order key is the static
GS-to-destination latency from the destination table.
"""
from __future__ import annotations

from datetime import timedelta
import json
import os
from pathlib import Path

from skyseed.pc.network import GroundStationZoneRoutingModel
from experiment.ut.destinations import latency_map, order_destinations, validate_destinations
from experiment.ut.routing import zone_candidates


def link_graph(link_state):
    """Split a link state into satellite adjacency and GS->satellite adjacency."""
    satellite_adjacency = {}
    ground_adjacency = {}
    for link_id in link_state:
        if not isinstance(link_id, (list, tuple)) or len(link_id) != 2:
            continue
        first, second = link_id
        if "satellite" in first and "satellite" in second:
            satellite_adjacency.setdefault(first, set()).add(second)
            satellite_adjacency.setdefault(second, set()).add(first)
        elif "satellite" in first and "gateway" in second:
            ground_adjacency.setdefault(second, set()).add(first)
        elif "satellite" in second and "gateway" in first:
            ground_adjacency.setdefault(first, set()).add(second)
    return satellite_adjacency, ground_adjacency


def reachable_grounds(link_state, serving, candidates):
    """GSs in ``candidates`` whose feeder is in the serving satellite's component."""
    satellite_adjacency, ground_adjacency = link_graph(link_state)
    seen = {serving}
    stack = [serving]
    while stack:
        current = stack.pop()
        for peer in satellite_adjacency.get(current, ()):
            if peer not in seen:
                seen.add(peer)
                stack.append(peer)
    return [ground for ground in candidates
            if ground_adjacency.get(ground, set()) & seen]


def serving_at(events, seconds):
    chosen = None
    for event in events:
        if float(event["seconds"]) <= seconds:
            chosen = event["node"]
        else:
            break
    if chosen is None and events:
        chosen = events[0]["node"]
    return chosen


def build_orderings(scene, link_plans, network, build, per_zone=None):
    """Build the per-zone destination orderings for one compiled experiment."""
    experiment = build.get("experiment") or {}
    destinations = validate_destinations(experiment.get("destinations") or [])
    if not destinations:
        return {"destinations": [], "zones": {}}
    uts = experiment.get("uts") or []
    if per_zone is None:
        per_zone = 3
    base_model = GroundStationZoneRoutingModel(ground_stations_per_zone=int(per_zone))
    candidates_by_zone = zone_candidates(base_model.ground_station_associations(scene), uts)
    schedules = build.get("zone_handover_schedules") or {}
    start = link_plans[0].start_time if link_plans else None
    plan_times = sorted({(plan.start_time - start).total_seconds() for plan in link_plans}) \
        if link_plans else []
    result = {"destinations": [entry["prefix"] for entry in destinations],
              "latencies": latency_map(destinations), "zones": {}}
    for zone, events in sorted(schedules.items()):
        events = sorted(events, key=lambda event: float(event["seconds"]))
        candidates = tuple(candidates_by_zone.get(zone, ()))
        times = set(plan_times)
        times.update(float(event["seconds"]) for event in events)
        samples = []
        for seconds in sorted(times):
            serving = serving_at(events, seconds)
            reachable = reachable_grounds(
                network.link_state_at(start + timedelta(seconds=seconds), link_plans),
                serving, candidates)
            samples.append({
                "seconds": seconds,
                "serving": serving,
                "reachable_candidates": reachable,
                "order": order_destinations(destinations, candidates, reachable),
            })
        result["zones"][zone] = {"candidates": list(candidates), "samples": samples}
    return result


def save_orderings(output, orderings):
    path = Path(output) / "agents" / "destination-orderings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(orderings, indent=2) + "\n")
    return path


def main(output=None):
    from skyseed import PlanningControl, Scene, load_plans

    output = Path(output or os.environ["SKYSEED_OUTPUT"])
    scene = Scene.load(output / "scene/scene.scene")
    build = json.loads((output / "build.json").read_text())
    link_plans = list(load_plans(output / "plans/logical/execution_link.plan"))
    network = PlanningControl(scene).get_layer("network-layer")
    per_zone = (build.get("routing") or {}).get("ground_stations_per_zone") or 3
    orderings = build_orderings(scene, link_plans, network, build, per_zone=per_zone)
    path = save_orderings(output, orderings)
    print("Destination orderings: {} -> {}".format(
        len(orderings.get("destinations", [])), path))
    return orderings


if __name__ == "__main__":
    main()
