"""Generate selected shells, real GS sites and geographic zones."""
import os
from datetime import datetime
from pathlib import Path

import yaml
from skyseed import Scene


# Select presets here; the rest of the example consumes the saved Scene.
# ``SKYSEED_SHELLS=S5`` selects another preset without editing the file.
MINIMAL = os.environ.get("SKYSEED_MINIMAL") == "1"
_DEFAULT_SHELLS = "S5" if MINIMAL else "S4"
SHELLS = tuple(name.strip() for name in os.environ.get("SKYSEED_SHELLS", _DEFAULT_SHELLS).split(",")
               if name.strip())
# Accelerated ground tracks for high-frequency handover demos: same altitude and
# coverage, one orbit per ``SKYSEED_PERIOD_S`` seconds instead of the Kepler period.
PERIOD_S = float(os.environ["SKYSEED_PERIOD_S"]) if os.environ.get("SKYSEED_PERIOD_S") else (
    300.0 if MINIMAL else None)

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


def build_scene(shells=SHELLS):
    data = Path(__file__).resolve().parents[2] / "data/starlink"
    presets = yaml.safe_load((data / "shells.yaml").read_text())["shells"]
    station_file = data / "ground_stations.yaml"
    stations = yaml.safe_load(station_file.read_text())["ground_stations"]

    # This example's fixed traffic endpoints; models and UT read this metadata.
    # ``ut_address`` stays the placeholder shown in displays; the terminal itself
    # is leased an address from ``ut_pool`` by its anchor GS at registration.
    # ``SKYSEED_UT_LAT/LON`` place the terminal where the shell actually has
    # coverage at the epoch (the default Hangzhou site has none for S5).
    ut_latitude = float(os.environ.get(
        "SKYSEED_UT_LAT", "26.2" if MINIMAL else "30.2741"))
    ut_longitude = float(os.environ.get(
        "SKYSEED_UT_LON", "-4.2" if MINIMAL else "120.1551"))
    scene = Scene(data={"experiment": {
        "ut_latitude_deg": ut_latitude,
        "ut_longitude_deg": ut_longitude,
        "ut_address": os.environ.get("SKYSEED_UT_ADDRESS", "192.0.2.2"),
        "ut_pool": os.environ.get("SKYSEED_UT_POOL", "192.0.2.0/24"),
        "selection": "UT site ({:.4f}, {:.4f}); fixed before route calculation".format(
            ut_latitude, ut_longitude),
        "ground_station_source": "data/starlink/ground_stations.yaml, frozen 2026-08-25",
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
            matches = [station for station in stations if station["display_name"].startswith(f"Starlink Gateway - {source_name},")]
            if len(matches) != 1:
                raise ValueError(f"GS {name!r} in {region!r}: expected one match for {source_name!r} "
                                 f"in {station_file}, found {len(matches)}")
            station, = matches
            scene.create_ground_station(name, node_id=station["ground_station_id"], group=group.group_id,
                                         latitude_deg=station["latitude_deg"],
                                         longitude_deg=station["longitude_deg"], elevation_m=station["elevation_m"])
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


if __name__ == "__main__":
    # ``SKYSEED_OUTPUT`` keeps an alternative scene/deployment out of the
    # tracked ``output/`` tree (e.g. the S5 high-frequency variant).
    output = Path(os.environ.get("SKYSEED_OUTPUT", Path(__file__).parent / "output")) / "scene"
    output.mkdir(parents=True, exist_ok=True)
    scene = build_scene()
    if os.environ.get("SKYSEED_MINIMAL") == "1":
        scene = minimal_scene(scene)
    scene.dump(output / "scene.scene")
    print(f"Scene saved: {len(scene.get_satellites())} satellites, "
          f"{len(scene.get_ground_stations())} GS, {len(scene.endpoints)} zones")
