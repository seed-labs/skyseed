"""Real attach: the terminal picks a satellite, that satellite picks a GS, then lock.

The shipped model associates a zone with the *nearest* ground station by
geography, which can be a site that sees nothing.  A real terminal instead:

1. sees the satellites above its horizon and attaches to the highest one;
2. that satellite already has a feeder link, so it picks a ground station it can
   reach right now;
3. the pair (terminal, that GS) is fixed for the rest of the run — later
   handovers only move the label the anchor pushes.

The decision is written into ``scene.data["experiment"]`` so routing, NAT and the
map all use the same anchor instead of re-deriving one each.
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


def best_satellite(scene, physical, timestamp, *, minimum_deg=5.0):
    """Highest satellite above the terminal's horizon at ``timestamp``."""
    experiment = scene.data["experiment"]
    observer = ground_ecef(experiment["ut_latitude_deg"], experiment["ut_longitude_deg"],
                           experiment.get("ut_elevation_m", 0.0))
    up = ground_up(experiment["ut_latitude_deg"], experiment["ut_longitude_deg"])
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
        raise ValueError("the terminal sees no satellite above {:.0f}deg at {}".format(
            minimum_deg, timestamp.isoformat()))
    ranked.sort(reverse=True)
    return ranked


def best_anchor(scene, physical, timestamp, satellite, *, minimum_deg=10.0):
    """Ground station that ``satellite`` can reach right now, nearest first."""
    grounds = {station.node_id: station for station in scene.get_ground_stations()}
    candidates = physical.candidates_at(timestamp, node_ids=[satellite])[satellite]
    reachable = [
        ((candidate.elevation_deg or 0.0), -(candidate.distance_m or 0.0), candidate.peer_id)
        for candidate in candidates
        if candidate.peer_id in grounds and (candidate.elevation_deg or 0.0) >= minimum_deg
    ]
    if not reachable:
        raise ValueError("{} sees no ground station above {:.0f}deg at {}".format(
            satellite, minimum_deg, timestamp.isoformat()))
    # Highest elevation first; among equals, the shorter feeder link wins.
    reachable.sort(reverse=True)
    elevation, negative_distance, node_id = reachable[0]
    return node_id, elevation, -negative_distance


def bootstrap(scene, physical, timestamp, *, access_prefix="10.200.0.0/30"):
    """Decide the initial satellite and the permanent anchor, and record both."""
    ranked = best_satellite(scene, physical, timestamp)
    elevation, satellite = ranked[0]
    anchor, anchor_elevation, distance_m = best_anchor(scene, physical, timestamp, satellite)
    experiment = scene.data["experiment"]
    experiment["initial_satellite"] = satellite
    experiment["anchor_gs"] = anchor
    experiment["bootstrap"] = {
        "satellite": satellite,
        "satellite_elevation_deg": round(elevation, 3),
        "anchor_gs": anchor,
        "anchor_elevation_deg": round(anchor_elevation, 3),
        "feeder_distance_m": round(distance_m, 1),
        "visible_satellites": len(ranked),
    }
    # The ground side addresses stations by index: ``emu.py`` creates
    # ``access<index>`` as 10.150.<index>.0/24 with the station at .254.
    stations = [station.node_id for station in scene.get_ground_stations()]
    ground_address = "10.150.{}.254".format(stations.index(anchor))
    plan = UtAccessPlan(
        ut_id="ut",
        zone=experiment["zone"],
        ut_lat=experiment["ut_latitude_deg"],
        ut_lon=experiment["ut_longitude_deg"],
        elevation_m=experiment.get("ut_elevation_m", 0.0),
        # The anchor leases the business address from this prefix at registration.
        service_address=experiment.get("ut_address", "192.0.2.2"),
        access_prefix=access_prefix,
        ut_access_address=access_prefix.split("/")[0].rsplit(".", 1)[0] + ".2",
        satellite_access_address=access_prefix.split("/")[0].rsplit(".", 1)[0] + ".1",
        initial_satellite=satellite,
        gs_control=(ground_address, GS_CONTROL_PORT),
    )
    experiment["ut_access_plan"] = {
        "ut_id": plan.ut_id, "zone": plan.zone, "initial_satellite": plan.initial_satellite,
        "anchor_gs": anchor, "ut_access_address": plan.ut_access_address,
        "satellite_access_address": plan.satellite_access_address,
        "service_address": plan.service_address,
    }
    return plan
