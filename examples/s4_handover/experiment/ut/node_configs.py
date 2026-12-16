"""Generate runtime agent configurations from a saved Scene and its plan facts.

Plan generation owns the topology facts (addresses, labels, the anchor).  This
module only turns those facts into the JSON documents the three agents read;
nothing here is baked into an image.
"""
from __future__ import annotations
import os

import json
import secrets
from pathlib import Path

from skyseed import load_plans
from skyseed.ut.configs import AGENT_CONTROL_PORT, GS_CONTROL_PORT, UT_CONTROL_PORT

# Addresses used by the milestone-A topology in emu.py.  Docker reserves the
# first address of a bridge for its gateway, so nodes use .2/.3.
MINIMAL_SATELLITE_BACKBONE = "10.150.0.2"
MINIMAL_GS_BACKBONE = "10.150.0.3"
MINIMAL_SATELLITE_ACCESS = "10.200.0.2"
MINIMAL_UT_ACCESS = "10.200.0.3"
MINIMAL_ACCESS_PREFIX = "10.200.0.0/24"


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def minimal_configs(scene):
    """Three agent configs for the UT, its bootstrap satellite and anchor GS."""
    experiment = scene.data["experiment"]
    satellites = scene.get_satellites()
    grounds = scene.get_ground_stations()
    if len(satellites) != 1 or len(grounds) != 1:
        raise ValueError("minimal configs need exactly one satellite and one ground station")
    satellite = satellites[0].node_id
    ground = grounds[0].node_id
    key = secrets.token_hex(32)
    label = 100

    ut = {
        "role": "ut",
        "ut_id": "ut",
        "zone": experiment["zone"],
        "key": key,
        "control_address": None,
        "leased_address": True,
        "control_port": UT_CONTROL_PORT,
        "default_satellite": satellite,
        "service_iface": "svc",
        "gs_control": [MINIMAL_GS_BACKBONE, GS_CONTROL_PORT],
        "retry_interval": 1.0,
        "prepare_timeout": 2.0,
        "links": {
            satellite: {
                "iface": "access",
                "address": MINIMAL_UT_ACCESS,
                "gateway": MINIMAL_SATELLITE_ACCESS,
                "control": [MINIMAL_SATELLITE_ACCESS, AGENT_CONTROL_PORT],
            }
        },
    }
    sat = {
        "role": "satellite",
        "sat_id": satellite,
        "key": key,
        "control_address": MINIMAL_SATELLITE_BACKBONE,
        "control_port": AGENT_CONTROL_PORT,
        "label": label,
        "uplink_label": label + 1,
        "gs_control": [MINIMAL_GS_BACKBONE, GS_CONTROL_PORT],
        "ut_control_port": UT_CONTROL_PORT,
        "grace_seconds": 1.0,
        "cancelled_ttl": 120,
        "probe_timeout": 0.3,
        "access": {"access": MINIMAL_ACCESS_PREFIX},
        "addresses": {"access": MINIMAL_SATELLITE_ACCESS},
        "gs_by_ut": {"ut": [MINIMAL_GS_BACKBONE, GS_CONTROL_PORT]},
    }
    gs = {
        "role": "gs",
        "gs_id": ground,
        "key": key,
        "control_address": MINIMAL_GS_BACKBONE,
        "control_port": GS_CONTROL_PORT,
        "grace_seconds": 1.0,
        "decision_margin": 0.2,
        "handover_lead": 3.0,
        "lease_seconds": 60,
        "backbone_iface": "backbone",
        "stable_ground_link": True,
        "anchor": {"gs_id": ground, "ground_address": MINIMAL_GS_BACKBONE,
                   "nat_source": None},
        "initial_satellite": satellite,
        "service_addresses": {"ut": experiment.get("ut_address", "192.0.2.2")},
        "satellites": {
            satellite: {
                "backbone": MINIMAL_SATELLITE_BACKBONE,
                "label": label,
                "control": [MINIMAL_SATELLITE_BACKBONE, AGENT_CONTROL_PORT],
            }
        },
        "address_pool": {"prefix": "192.0.2.0/24", "first": 10, "last": 250},
    }
    manifest = {
        "mode": "minimal",
        "zone": experiment["zone"],
        "satellite": satellite,
        "anchor_gs": ground,
        "ut": "ut",
        "nodes": {
            satellite: {"role": "satellite", "kind": "satellite"},
            ground: {"role": "gs", "kind": "ground_station"},
        },
    }
    return {"key": key, "configs": {"ut": ut, satellite: sat, ground: gs},
            "manifest": manifest}


def _link_addresses(links):
    """``(a, b) -> (address_a, address_b)`` for every planned static link."""
    result = {}
    for link in links:
        first, second = link["endpoints"]
        pair = (first["address"].split("/")[0], second["address"].split("/")[0])
        result[(first["node_id"], second["node_id"])] = pair
        result[(second["node_id"], first["node_id"])] = (pair[1], pair[0])
    return result


def _first_link_targets(plan_path: Path):
    """All link targets, including bootstrap feeders established after t=0."""
    links = []
    seen = False
    for plan in load_plans(plan_path):
        if getattr(plan, "stream", None) == "link":
            seen = True
            links.extend(plan.targets.get("links", ()))
    if not seen:
        raise ValueError(f"no link plan in {plan_path}")
    return links


def full_configs(scene, output: Path):
    """One config per S5 node plus one per configured UT.

    Multi-UT invariants: every UT has its own /24 lease pool and its own anchor
    control address; a satellite relays each UT to that UT's anchor through the
    ``gs_by_ut`` map.
    """
    output = Path(output)
    build = json.loads((output / "build.json").read_text())
    experiment = build["experiment"]
    uts = experiment.get("uts") or [{
        "ut_id": "ut", "zone": experiment["zone"], "pool": experiment["ut_pool"],
        "service_address": experiment["ut_address"], "initial_satellite":
        experiment["initial_satellite"], "anchor_gs": experiment["anchor_gs"],
    }]
    links = _first_link_targets(output / "plans/physical/bpf.plan")
    addresses = _link_addresses(links)
    for ut in uts:
        if (ut["anchor_gs"], ut["initial_satellite"]) not in addresses:
            raise ValueError(
                "UT {}: {} has no planned feeder to {}; AnchoredLinkSelection "
                "must force that link".format(ut["ut_id"], ut["initial_satellite"],
                                              ut["anchor_gs"]))
    satellites = sorted(node.node_id for node in scene.get_satellites())
    grounds = sorted(node.node_id for node in scene.get_ground_stations())
    multi_gs = os.environ.get("SKYSEED_MULTI_GS") == "1"
    candidates_by_zone = {}
    if multi_gs:
        from skyseed.pc.network import GroundStationZoneRoutingModel
        from experiment.ut.routing import zone_candidates
        base = GroundStationZoneRoutingModel(
            ground_stations_per_zone=int(os.environ.get("SKYSEED_ANCHORS_PER_ZONE", "3"))
        ).ground_station_associations(scene)
        candidates_by_zone = zone_candidates(base, uts)
    key = secrets.token_hex(32)
    labels = {(satellite, ut["ut_id"]): 100 + index * 10 + ut_index
              for index, satellite in enumerate(satellites)
              for ut_index, ut in enumerate(uts)}
    uplinks = {satellite: 1000 + index for index, satellite in enumerate(satellites)}

    ut_configs = {}
    for ut_index, ut in enumerate(uts):
        interface = "ssut{}".format(ut_index + 1)
        base = 11 + ut_index
        ut_configs[ut["ut_id"]] = {
            "role": "ut",
            "ut_id": ut["ut_id"],
            "zone": ut["zone"],
            "zone_schedule_ref": ut["zone"],
            "key": key,
            "control_address": None,
            "leased_address": True,
            "control_port": UT_CONTROL_PORT,
            "default_satellite": ut["initial_satellite"],
            "service_iface": "svc",
            "gs_control": ["10.99.{}.2".format(ut_index + 1), GS_CONTROL_PORT],
            "retry_interval": 1.0,
            "prepare_timeout": 2.0,
            "links": {
                ut["initial_satellite"]: {
                    "iface": interface,
                    "address": "169.254.{}.2".format(base),
                    "gateway": "169.254.{}.1".format(base),
                    "control": ["169.254.{}.1".format(base), AGENT_CONTROL_PORT],
                }
            },
        }

    satellite_configs = {
        satellite: {
            "role": "satellite",
            "sat_id": satellite,
            "key": key,
            "control_address": next(
                ("10.99.{}.1".format(index + 1) for index, ut in enumerate(uts)
                 if ut["initial_satellite"] == satellite), "0.0.0.0"),
            "control_port": AGENT_CONTROL_PORT,
            "label": labels[(satellite, uts[0]["ut_id"])],
            "uplink_label": uplinks[satellite],
            "gs_control": ["10.99.1.2", GS_CONTROL_PORT],
            "ut_control_port": UT_CONTROL_PORT,
            "grace_seconds": 1.0,
            "cancelled_ttl": 120,
            "probe_timeout": 0.3,
            "access": {"ssut{}".format(index + 1): "169.254.{}.0/30".format(11 + index)
                       for index, _ut in enumerate(uts)},
            "addresses": {"ssut{}".format(index + 1): "169.254.{}.1".format(11 + index)
                          for index, _ut in enumerate(uts)},
            "labels": {ut["ut_id"]: labels[(satellite, ut["ut_id"])] for ut in uts},
            "gs_by_ut": {
                ut["ut_id"]: ["10.99.{}.2".format(index + 1), GS_CONTROL_PORT]
                for index, ut in enumerate(uts)
            },
        }
        for satellite in satellites
    }

    ground_configs = {}
    for ground in grounds:
        anchored = [(index, ut) for index, ut in enumerate(uts)
                    if ut["anchor_gs"] == ground]
        primary_index, primary = (anchored[0] if anchored else (0, uts[0]))
        table = {}
        for satellite in satellites:
            control = addresses[(ground, satellite)][1] if (ground, satellite) in addresses else "0.0.0.0"
            for index, ut in anchored:
                if ut["initial_satellite"] == satellite:
                    control = "10.99.{}.1".format(index + 1)
            table[satellite] = {
                "backbone": addresses[(ground, satellite)][1]
                if (ground, satellite) in addresses else "0.0.0.0",
                "label": labels[(satellite, primary["ut_id"])],
                "control": [control, AGENT_CONTROL_PORT],
            }
        ground_configs[ground] = {
            "role": "gs",
            "gs_id": ground,
            "key": key,
            "control_address": "10.99.{}.2".format(primary_index + 1) if anchored else "0.0.0.0",
            "control_port": GS_CONTROL_PORT,
            "grace_seconds": 1.0,
            "decision_margin": 0.2,
            "handover_lead": 3.0,
            "lease_seconds": 60,
            "backbone_iface": "backbone",
            "stable_ground_link": True,
            "anchor": {"gs_id": ground,
                       "ground_address": "10.99.{}.2".format(primary_index + 1)
                       if anchored else "0.0.0.0",
                       "nat_source": primary["pool"]},
            "initial_satellite": primary["initial_satellite"],
            "service_addresses": {ut["ut_id"]: ut["service_address"] for _i, ut in anchored},
            "service_pools": {ut["ut_id"]: ut["pool"] for _i, ut in anchored}
            or {uts[0]["ut_id"]: uts[0]["service_address"]},
            "satellites": table,
            "address_pool": {"prefix": primary["pool"], "first": 10, "last": 250},
        }

    if multi_gs:
        for ground, configuration in ground_configs.items():
            anchored = [ut for ut in uts if ut["anchor_gs"] == ground]
            configuration["candidates"] = {
                ut["ut_id"]: list(candidates_by_zone.get(ut["zone"], ()))
                for ut in anchored}

    if os.environ.get("SKYSEED_ADDRESS_MODE") == "slash32":
        # The address is dynamic, but it must stay inside the terminal's own
        # carved /24: older pool-based routing rules match that /24, and giving
        # every terminal an address from the same /24 would let the first
        # terminal's rule capture all of them.  NAT and the push rules are /32.
        for ground, configuration in ground_configs.items():
            configuration["address_pool"] = {
                "prefix": os.environ.get("SKYSEED_ADDRESS_POOL", "198.19.0.0/16"),
                "first": 10, "last": 250}
            configuration["service_addresses"] = {}
            configuration["service_pools"] = dict(configuration.get("service_pools") or {})

    station_ids = [station.node_id for station in scene.get_ground_stations()]
    manifest_uts = []
    for index, ut in enumerate(uts):
        scheduled = build.get("handover_schedules", {}).get(ut["ut_id"], [])
        satellites_in_use = sorted({event["node"] for event in scheduled}
                                   | {ut["initial_satellite"]}) or satellites
        manifest_uts.append({
            "ut_id": ut["ut_id"],
            "zone": ut["zone"],
            "latitude_deg": ut["latitude_deg"],
            "longitude_deg": ut["longitude_deg"],
            "satellite": ut["initial_satellite"],
            "anchor_gs": ut["anchor_gs"],
            "anchor_control": "10.99.{}.2".format(index + 1),
            "satellite_control": "10.99.{}.1".format(index + 1),
            "pool": ut["pool"],
            "service_address": ut["service_address"],
            "access_index": station_ids.index(ut["anchor_gs"]),
            "echo_address": "10.150.{}.10".format(station_ids.index(ut["anchor_gs"])),
            "satellites": satellites_in_use,
            **({"candidates": list(candidates_by_zone.get(ut["zone"], ()))}
               if multi_gs else {}),
        })
    destinations = experiment.get("destinations") or []
    manifest = {
        "mode": "full",
        "uts": manifest_uts,
        **({"destinations": destinations} if destinations else {}),
        "satellite": manifest_uts[0]["satellite"],
        "anchor_gs": manifest_uts[0]["anchor_gs"],
        "anchor_control": manifest_uts[0]["anchor_control"],
        "ut_pool": manifest_uts[0]["pool"],
        "ut": manifest_uts[0]["ut_id"],
        "nodes": {
            **{satellite: {"role": "satellite", "kind": "satellite"}
               for satellite in satellites},
            **{ground: {"role": "gs", "kind": "ground_station"} for ground in grounds},
        },
    }
    return {
        "key": key,
        "configs": {**ut_configs, **satellite_configs, **ground_configs},
        "manifest": manifest,
    }


def save_configs(output: Path, generated) -> Path:
    """Write ``agents/<node>.json`` plus a manifest consumed by run.py."""
    output = Path(output)
    directory = output / "agents"
    if directory.exists():
        for path in directory.glob("*.json"):
            path.unlink()
    for node_id, config in generated["configs"].items():
        _write_json(directory / f"{node_id}.json", config)
    manifest = dict(generated["manifest"])
    manifest["key"] = generated["key"]
    manifest["config_directory"] = str(directory)
    _write_json(directory / "manifest.json", manifest)
    return directory / "manifest.json"
