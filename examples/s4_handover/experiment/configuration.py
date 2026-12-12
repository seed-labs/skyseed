"""Save the experiment settings and per-UT planned service changes."""
import json

from .perturbation import outage_description


def _schedule_for(ut, route_evaluations, start):
    schedule = []
    previous = object()
    for evaluation in route_evaluations:
        node = evaluation.assignments.get(ut["zone"])
        if node is not None and node != previous:
            schedule.append({"seconds": (evaluation.timestamp - start).total_seconds(),
                             "node": node})
            previous = node
    return schedule


def group_zone_schedules(uts, schedules):
    """Deduplicate per-UT schedules by zone; same-zone schedules must agree."""
    zones = {}
    for ut in uts:
        zone = ut["zone"]
        schedule = schedules[ut["ut_id"]]
        if zone in zones and zones[zone] != schedule:
            raise ValueError("same-zone schedules differ for {}".format(zone))
        zones[zone] = schedule
    return zones


def save_configuration(output, pc, duration, route_evaluations):
    scene = pc.scene
    network = pc.get_layer("network-layer")
    link = pc.get_layer("link-layer")
    associations = dict(network.routing_model.ground_station_associations(scene))
    experiment = dict(scene.data["experiment"])
    uts = experiment.get("uts") or [{
        "ut_id": "ut", "zone": experiment["zone"],
        "anchor_gs": experiment.get("anchor_gs"),
    }]
    grounds = list(dict.fromkeys(ut.get("anchor_gs") for ut in uts if ut.get("anchor_gs")))
    experiment["ground_stations"] = grounds
    experiment["ground_station"] = grounds[0] if grounds else None
    start = route_evaluations[0].timestamp if route_evaluations else None
    schedules = {}
    for ut in uts:
        schedules[ut["ut_id"]] = (_schedule_for(ut, route_evaluations, start)
                                  if start is not None else [])
    zone_schedules = group_zone_schedules(uts, schedules)
    combined = []
    for ut in uts:
        for event in schedules[ut["ut_id"]]:
            combined.append({**event, "ut_id": ut["ut_id"]})
    combined.sort(key=lambda event: (event["seconds"], event["ut_id"]))
    summary = {"simulated_seconds": duration,
               "satellites": len(scene.get_satellites()),
               "ground_stations": len(scene.get_ground_stations()),
               "zones": len(scene.endpoints),
               "experiment": experiment,
               "handover_schedules": schedules,
               "zone_handover_schedules": zone_schedules,
               "handover_schedule": combined,
               "routing": {"model": type(network.routing_model).__name__,
                           "ground_stations_per_zone": network.routing_model.ground_stations_per_zone,
                           "associations": associations,
                           "service_min_elevation_deg": network.service_assignment_model.min_elevation_deg,
                           "ground_min_elevation_deg": pc.get_layer(
                               "physical-layer").candidate_model.min_ground_elevation_deg},
               "perturbation": outage_description(link.perturbation_model)}
    (output / "build.json").write_text(json.dumps(summary, indent=2) + "\n")

    lines = ["# Planned UT service changes / UT 计划服务星变化", "",
             "Times repeat each cycle. Actual attachment follows adoption receipts, not this table.",
             "每轮重复这些计划时刻；实际接入跟随已采用回执，可能稍晚。初次接入可能等待建链。", ""]
    for ut in uts:
        schedule = schedules[ut["ut_id"]]
        lines += ["## {} ({})".format(ut["ut_id"], ut.get("anchor_gs", "")), "",
                  "| Cycle time / 轮内时刻 | Serving node / 服务卫星 |",
                  "|---|---|"]
        for event in schedule:
            seconds = event["seconds"]
            lines.append("| {:02d}:{:04.1f} ({:g}s) | `{}` |".format(
                int(seconds // 60), seconds % 60, seconds, event["node"]))
        lines.append("")
    lines += ["600s: jump to the start topology / 回到起点拓扑，容器与 UT IP 保留。", ""]
    (output / "observations/handover-times.md").write_text("\n".join(lines))
