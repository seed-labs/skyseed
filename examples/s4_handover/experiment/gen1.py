"""Shared Starlink Gen1 layout and Hangzhou terminal for the handover examples."""
from datetime import datetime
import json
from pathlib import Path

import yaml


DATA = Path(__file__).resolve().parents[3] / "data/starlink"
COHORT = DATA / "gateway-capacity/scale-sites-2026-11-30.json"


def cohort():
    return json.loads(COHORT.read_text())["sites"]


def gen1_scene(scene, shells, sites):
    presets = yaml.safe_load((DATA / "shells.yaml").read_text())["shells"]
    scene.create_constellation("Starlink-Gen1")
    for name in shells:
        settings = dict(presets[name])
        settings["epoch"] = datetime.fromisoformat(settings.pop("epoch_utc"))
        scene.create_shell(name, constellation="Starlink-Gen1", **settings)

    groups = {}
    for station in sites:
        region = station["group"]
        if region not in groups:
            groups[region] = scene.create_ground_station_group(region)
        scene.create_ground_station(station["name"], node_id=station["ground_station_id"],
                                    group=groups[region].group_id, latitude_deg=station["latitude_deg"],
                                    longitude_deg=station["longitude_deg"], elevation_m=station.get("elevation_m", 0),
                                    data={k: station[k] for k in ("country_code", "country_or_territory") if station.get(k)})
    scene.create_default_zones()
    experiment = scene.data["experiment"]
    experiment["zone"] = containing_zone(scene, experiment["ut_latitude_deg"],
                                         experiment["ut_longitude_deg"])
    return scene


def containing_zone(scene, latitude, longitude):
    """Locate the UT in this example's rectangular default Zone grid."""
    for zone in scene.get_endpoints("geographic-zone/v1"):
        bounds = zone.data["bounds"]
        west, east = bounds["west_deg"], bounds["east_deg"]
        in_longitude = west <= longitude < east
        if west > east:
            in_longitude = longitude >= west or longitude < east
        if bounds["south_deg"] <= latitude < bounds["north_deg"] and in_longitude:
            return zone.endpoint_id
    raise ValueError(f"UT location ({latitude}, {longitude}) is outside the Zone grid")


def save_scene(scene, directory):
    output = directory / "output/scene"
    output.mkdir(parents=True, exist_ok=True)
    scene.dump(output / "scene.scene")
    print(f"Scene saved: {len(scene.get_satellites())} satellites, "
          f"{len(scene.get_ground_stations())} GS, {len(scene.endpoints)} zones")
