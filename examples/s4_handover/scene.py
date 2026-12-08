"""Generate selected shells, real GS sites and geographic zones."""
from pathlib import Path

import yaml
from skyseed import Scene

if __package__:
    from .experiment.gen1 import DATA, cohort, containing_zone, gen1_scene, save_scene
else:
    from experiment.gen1 import DATA, cohort, containing_zone, gen1_scene, save_scene


# Select presets here; the rest of the example consumes the saved Scene.
SHELLS = ("S4",)                  # e.g. ("S5",) or ("S1", "S2", "S3")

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


# These five earlier S4 sites are outside the 205-site cohort.
OTHER_COUNTRIES = {"Cabo San Lucas": ("MX", "Mexico"), "Iqaluit": ("CA", "Canada"),
                   "Virginia Beach": ("US", "United States"), "Aerzen": ("DE", "Germany"),
                   "Toonpan": ("AU", "Australia")}


def build_scene(shells=SHELLS):
    # This example's fixed traffic endpoints; models and UT read this metadata.
    scene = Scene(data={"experiment": {
        "ut_latitude_deg": 30.2741,
        "ut_longitude_deg": 120.1551,
        "ut_address": "192.0.2.2",
        "selection": "Hangzhou UT location; fixed before route calculation",
        "ground_station_source": "data/starlink/ground_stations.yaml, frozen 2026-08-25",
    }})
    countries = {s["ground_station_id"]: (s["country_code"], s["country_or_territory"]) for s in cohort()}
    station_file = DATA / "ground_stations.yaml"
    stations = yaml.safe_load(station_file.read_text())["ground_stations"]
    selected = []
    for region, names in STATIONS.items():
        for name in names:
            source_name = SOURCE_NAMES.get(name, name)
            matches = [station for station in stations if station["display_name"].startswith(f"Starlink Gateway - {source_name},")]
            if len(matches) != 1:
                raise ValueError(f"GS {name!r} in {region!r}: expected one match for {source_name!r} "
                                 f"in {station_file}, found {len(matches)}")
            station, = matches
            code, country = OTHER_COUNTRIES[name] if name in OTHER_COUNTRIES else countries.get(station["ground_station_id"], (None, None))
            selected.append(dict(station, name=name, group=region, country_code=code, country_or_territory=country))
    return gen1_scene(scene, shells, selected)


if __name__ == "__main__":
    save_scene(build_scene(), Path(__file__).parent)
