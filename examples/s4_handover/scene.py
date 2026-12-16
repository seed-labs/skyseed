"""Generate the selected shells, real GS sites, zones and configurable UTs."""
import ipaddress
import os
from datetime import datetime
from pathlib import Path

import yaml
from skyseed import Scene

from experiment.ut.experiment_config import load_experiment_config

# One YAML file controls the experiment; environment variables remain for
# backward-compatible one-off runs.
CONFIG = load_experiment_config()
MINIMAL = os.environ.get("SKYSEED_MINIMAL") == "1"
SHELLS = tuple(name.strip() for name in os.environ.get(
    "SKYSEED_SHELLS", ",".join(CONFIG["constellation"])).split(",") if name.strip())
PERIOD_S = float(os.environ["SKYSEED_PERIOD_S"]) if os.environ.get("SKYSEED_PERIOD_S") else (
    300.0 if MINIMAL else CONFIG.get("period_s"))

# Fixed geographic selection, made before calculating coverage or paths.
STATIONS = {
    "North America": ["Redmond", "Cabo San Lucas", "Iqaluit", "Sambro Creek", "Virginia Beach"],
    "South America": ["Punta Arenas", "Manaus", "Lima", "Bogota", "Porto Alegre"],
    "Europe": ["Goonhilly", "Frankfurt", "Kaunas", "Ibi", "Marsala",
               "Woodwalton", "Hoofddorp", "Aerzen", "Milano"],
    "Africa": ["Lekki"],
    "Asia": ["Akita", "Otaru", "Hitachinaka", "Yamaguchi",
             "Singapore", "Cikarang Barat", "Kendari"],
    "Oceania": ["Cataby", "Awarua", "Toonpan", "Broken Hill", "Suva"],
}

# Keep the source dataset's spelling separate from the displayed site name.
SOURCE_NAMES = {"Hoofddorp": "Hoofddorf"}


def minimal_scene(scene, *, satellite=None, ground_station=None):
    """Keep only the bootstrap satellite and its anchor GS.

    Milestone A needs a three-node control plane (UT, one satellite, one GS).
    Deriving it from the full Scene preserves the real orbit phase and site
    coordinates, so the elevation and node identities match the S5 plan.
    """
    experiment = scene.data["experiment"]
    satellite_id = satellite or os.environ.get(
        "SKYSEED_MINIMAL_SATELLITE", "s5-orbit-003-satellite-0004")
    ground_id = ground_station or os.environ.get(
        "SKYSEED_MINIMAL_GS", "starlink-gateway-299ae9f9410c")
    sat = scene.get_node(satellite_id)
    ground = scene.get_node(ground_id)
    if sat.kind != "satellite" or ground.kind != "ground_station":
        raise ValueError("minimal scene requires one satellite and one ground station")
    minimal = Scene(data=scene.data)
    shell = sat.orbit.shell
    for group in (shell.constellation, shell, sat.orbit, ground.group):
        if group is not None:
            minimal.add_group(group)
    minimal.add_node(sat)
    minimal.add_node(ground)
    minimal.add_endpoint(scene.get_endpoint(experiment["zone"]))
    return minimal


def _ut_entries(config, scene, count):
    entries = []
    pools = config["ut_pools"][:count]
    # ``SKYSEED_ADDRESS_MODE=slash32``: take every terminal address from one
    # global pool instead of one scattered /24 per terminal.  Each terminal
    # still owns a /24 for now (the per-/24 routes and NAT rules depend on it);
    # collapsing those to /32 host routes is the next, coupled step.
    slash32 = os.environ.get("SKYSEED_ADDRESS_MODE") == "slash32"
    global_pool = ipaddress.ip_network(
        os.environ.get("SKYSEED_ADDRESS_POOL", "198.19.0.0/16"), strict=False)
    for index, (latitude, longitude) in enumerate(config["locations"][:count]):
        pool = ipaddress.ip_network(pools[index])
        if slash32:
            base = int(global_pool.network_address) + index * 256
            if base + 255 > int(global_pool.broadcast_address):
                raise ValueError(
                    "global address pool {} cannot hold {} terminal /24s".format(
                        global_pool, count))
            pool = ipaddress.ip_network("{}/24".format(ipaddress.ip_address(base)))
        ut_id = "ut" if count == 1 else "ut{}".format(index + 1)
        zone = containing_zone(scene, latitude, longitude)
        entries.append({
            "ut_id": ut_id,
            "latitude_deg": latitude,
            "longitude_deg": longitude,
            "zone": zone,
            "pool": str(pool),
            "service_address": str(pool.network_address + 10),
            "access_prefix": "10.200.{}.0/30".format(index),
        })
    zones = [entry["zone"] for entry in entries]
    if config.get("require_distinct_anchors", True) and len(set(zones)) != len(zones):
        raise ValueError("each UT must be in a different Zone; got {}".format(zones))
    return entries


def build_scene(shells=None, config=None):
    config = CONFIG if config is None else config
    shells = SHELLS if shells is None else shells
    count = 1 if MINIMAL else int(config["num_uts"])
    if os.environ.get("SKYSEED_UT_LAT") or os.environ.get("SKYSEED_UT_LON"):
        config = dict(config)
        config["locations"] = [(float(os.environ.get("SKYSEED_UT_LAT", "30.2741")),
                                float(os.environ.get("SKYSEED_UT_LON", "120.1551")))] + list(
            config["locations"][1:])
    locations = config["locations"][:count]
    data = Path(__file__).resolve().parents[2] / "data/starlink"
    presets = yaml.safe_load((data / "shells.yaml").read_text())["shells"]
    station_file = data / "ground_stations.yaml"
    stations = yaml.safe_load(station_file.read_text())["ground_stations"]

    scene = Scene(data={"experiment": {
        "constellation": list(shells),
        "period_s": PERIOD_S,
        "num_uts": count,
        "ut_pool_base": config["ut_pool"],
        "ut_pools": config["ut_pools"][:count],
        "selection": "; ".join(
            "UT{} ({:.4f}, {:.4f})".format(index + 1, latitude, longitude)
            for index, (latitude, longitude) in enumerate(locations)),
        "ground_station_source": "data/starlink/ground_stations.yaml, frozen 2026-08-25",
        "destinations": config.get("destinations", []),
    }})
    scene.create_constellation("Starlink")
    for name in shells:
        settings = dict(presets[name])
        settings["epoch"] = datetime.fromisoformat(settings.pop("epoch_utc"))
        if PERIOD_S is not None:
            settings["period_s"] = PERIOD_S
        scene.create_shell(name, constellation="Starlink", **settings)

    for region, names in STATIONS.items():
        group = scene.create_ground_station_group(region)
        for name in names:
            source_name = SOURCE_NAMES.get(name, name)
            matches = [station for station in stations
                       if station["display_name"].startswith(
                           f"Starlink Gateway - {source_name},")]
            if len(matches) != 1:
                raise ValueError(f"GS {name!r} in {region!r}: expected one match for {source_name!r} "
                                 f"in {station_file}, found {len(matches)}")
            station, = matches
            scene.create_ground_station(name, node_id=station["ground_station_id"],
                                        group=group.group_id,
                                        latitude_deg=station["latitude_deg"],
                                        longitude_deg=station["longitude_deg"],
                                        elevation_m=station["elevation_m"])
    scene.create_default_zones()
    experiment = scene.data["experiment"]
    uts = _ut_entries(config, scene, count)
    experiment["uts"] = uts
    first = uts[0]
    # Backward-compatible single-UT fields: existing single-UT tools read these.
    experiment.update({
        "ut_latitude_deg": first["latitude_deg"],
        "ut_longitude_deg": first["longitude_deg"],
        "ut_address": first["service_address"],
        "ut_pool": first["pool"],
        "zone": first["zone"],
        "duration": config.get("duration", 600),
        "require_distinct_anchors": config.get("require_distinct_anchors", True),
    })
    return scene


def containing_zone(scene, latitude, longitude):
    """Locate a UT in this example's rectangular default Zone grid."""
    for zone in scene.get_endpoints("geographic-zone/v1"):
        bounds = zone.data["bounds"]
        west, east = bounds["west_deg"], bounds["east_deg"]
        in_longitude = west <= longitude < east
        if west > east:
            in_longitude = longitude >= west or longitude < east
        if bounds["south_deg"] <= latitude < bounds["north_deg"] and in_longitude:
            return zone.endpoint_id
    raise ValueError(f"UT location ({latitude}, {longitude}) is outside the Zone grid")


if __name__ == "__main__":
    # ``SKYSEED_OUTPUT`` keeps an alternative scene/deployment out of the
    # tracked ``output/`` tree.
    output = Path(os.environ.get("SKYSEED_OUTPUT", Path(__file__).parent / "output")) / "scene"
    output.mkdir(parents=True, exist_ok=True)
    scene = build_scene()
    if os.environ.get("SKYSEED_MINIMAL") == "1":
        scene = minimal_scene(scene)
    scene.dump(output / "scene.scene")
    experiment = scene.data["experiment"]
    print("Scene saved: {} satellites, {} GS, {} zones, {} UTs".format(
        len(scene.get_satellites()), len(scene.get_ground_stations()),
        len(scene.endpoints), len(experiment.get("uts", ()))))
    for ut in experiment.get("uts", ()):
        print("  {}  {:.4f},{:.4f}  zone={}  pool={}".format(
            ut["ut_id"], ut["latitude_deg"], ut["longitude_deg"], ut["zone"], ut["pool"]))
