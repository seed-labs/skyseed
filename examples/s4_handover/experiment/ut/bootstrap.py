"""Real attach for one or many terminals: sat -> reachable GS -> lock.

Each terminal independently:
1. sees the satellites above its horizon and attaches to the highest one;
2. that satellite picks a ground station it can reach right now;
3. the pair is fixed for the run — later handovers only move labels.

Anchors are distinct per terminal: three terminals sharing one GS would share
its NAT/address pool and defeat the independent-lease test.
"""
from __future__ import annotations

from math import asin, degrees, sqrt

from skyseed.pc.access import GS_CONTROL_PORT, UtAccessPlan
from skyseed.pc.physical.earth_geometry import earth_visible, ground_ecef, ground_up


def _elevation_deg(observer, target, up):
    delta = tuple(t - o for t, o in zip(target, observer))
    length = sqrt(sum(value * value for value in delta)) or 1.0
    sine = sum(a * b for a, b in zip(delta, up)) / length
    return degrees(asin(max(-1.0, min(1.0, sine))))


def best_satellite(scene, physical, timestamp, *, latitude=None, longitude=None,
                   minimum_deg=25.0):
    """Highest satellite above a point's horizon at ``timestamp``."""
    experiment = scene.data["experiment"]
    latitude = experiment["ut_latitude_deg"] if latitude is None else latitude
    longitude = experiment["ut_longitude_deg"] if longitude is None else longitude
    observer = ground_ecef(latitude, longitude, experiment.get("ut_elevation_m", 0.0))
    up = ground_up(latitude, longitude)
    snapshot = physical.snapshot_at(timestamp)
    ranked = []
    for satellite in scene.get_satellites():
        position = snapshot.states[satellite.node_id].position_m
        if not earth_visible(observer, position):
            continue
        elevation = _elevation_deg(observer, position, up)
        if elevation >= minimum_deg:
            ranked.append((elevation, satellite.node_id))
    if not ranked:
        raise ValueError("the terminal at ({}, {}) sees no satellite above {:.0f}deg at {}".format(
            latitude, longitude, minimum_deg, timestamp.isoformat()))
    ranked.sort(reverse=True)
    return ranked


def best_anchor(scene, physical, timestamp, satellite, *, minimum_deg=25.0, exclude=()):
    """Ground station that ``satellite`` can reach now, highest elevation first."""
    grounds = {station.node_id: station for station in scene.get_ground_stations()}
    candidates = physical.candidates_at(timestamp, node_ids=[satellite])[satellite]
    reachable = [
        ((candidate.elevation_deg or 0.0), -(candidate.distance_m or 0.0), candidate.peer_id)
        for candidate in candidates
        if candidate.peer_id in grounds and candidate.peer_id not in exclude
        and (candidate.elevation_deg or 0.0) >= minimum_deg
    ]
    if not reachable:
        raise ValueError("{} sees no unclaimed ground station above {:.0f}deg at {}".format(
            satellite, minimum_deg, timestamp.isoformat()))
    reachable.sort(reverse=True)
    elevation, negative_distance, node_id = reachable[0]
    return node_id, elevation, -negative_distance


def _access_plan(scene, ut, satellite, anchor, anchor_elevation, distance_m, elevation):
    stations = [station.node_id for station in scene.get_ground_stations()]
    ground_address = "10.150.{}.254".format(stations.index(anchor))
    plan = UtAccessPlan(
        ut_id=ut["ut_id"],
        zone=ut["zone"],
        ut_lat=ut["latitude_deg"],
        ut_lon=ut["longitude_deg"],
        elevation_m=scene.data["experiment"].get("ut_elevation_m", 0.0),
        service_address=ut["service_address"],
        access_prefix=ut["access_prefix"],
        ut_access_address=ut["access_prefix"].split("/")[0].rsplit(".", 1)[0] + ".2",
        satellite_access_address=ut["access_prefix"].split("/")[0].rsplit(".", 1)[0] + ".1",
        initial_satellite=satellite,
        gs_control=(ground_address, GS_CONTROL_PORT),
    )
    return plan, {
        "satellite": satellite,
        "satellite_elevation_deg": round(elevation, 3),
        "anchor_gs": anchor,
        "anchor_elevation_deg": round(anchor_elevation, 3),
        "feeder_distance_m": round(distance_m, 1),
        "gs_control": [ground_address, GS_CONTROL_PORT],
    }


def bootstrap(scene, physical, timestamp):
    """Choose and lock one satellite/anchor pair for every configured UT."""
    experiment = scene.data["experiment"]
    uts = experiment.get("uts")
    if not uts:
        uts = [{
            "ut_id": "ut",
            "latitude_deg": experiment["ut_latitude_deg"],
            "longitude_deg": experiment["ut_longitude_deg"],
            "zone": experiment["zone"],
            "pool": experiment.get("ut_pool", "192.0.2.0/24"),
            "service_address": experiment.get("ut_address", "192.0.2.10"),
            "access_prefix": "10.200.0.0/30",
        }]
    used_anchors = set()
    plans = []
    bootstraps = []
    for ut in uts:
        ranked = best_satellite(scene, physical, timestamp,
                                latitude=ut["latitude_deg"], longitude=ut["longitude_deg"])
        chosen = None
        for elevation, satellite in ranked:
            try:
                anchor, anchor_elevation, distance_m = best_anchor(
                    scene, physical, timestamp, satellite, exclude=used_anchors)
            except ValueError:
                continue
            chosen = (elevation, satellite, anchor, anchor_elevation, distance_m)
            break
        if chosen is None:
            raise ValueError(
                "no distinct anchor available for {}; visible satellites: {}".format(
                    ut["ut_id"], [node for _, node in ranked]))
        elevation, satellite, anchor, anchor_elevation, distance_m = chosen
        used_anchors.add(anchor)
        plan, decision = _access_plan(scene, ut, satellite, anchor, anchor_elevation,
                                      distance_m, elevation)
        ut.update({
            "initial_satellite": satellite,
            "anchor_gs": anchor,
            "bootstrap": decision,
            "gs_control": decision["gs_control"],
            "access_plan": {
                "ut_id": plan.ut_id, "zone": plan.zone,
                "initial_satellite": plan.initial_satellite,
                "anchor_gs": anchor,
                "ut_access_address": plan.ut_access_address,
                "satellite_access_address": plan.satellite_access_address,
                "service_address": plan.service_address,
            },
        })
        plans.append(plan)
        bootstraps.append({**decision, "ut_id": ut["ut_id"]})

    experiment["bootstraps"] = bootstraps
    experiment["ground_stations"] = [ut["anchor_gs"] for ut in uts]
    experiment["ground_station"] = uts[0]["anchor_gs"]
    # Backward-compatible single-UT decisions.
    experiment["initial_satellite"] = uts[0]["initial_satellite"]
    experiment["anchor_gs"] = uts[0]["anchor_gs"]
    experiment["bootstrap"] = uts[0]["bootstrap"]
    experiment["ut_access_plan"] = uts[0]["access_plan"]
    return plans
