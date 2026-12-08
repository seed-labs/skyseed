"""Two complete Gen1 shells and the dated international gateway cohort."""
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skyseed import Scene
from examples.s4_handover.experiment.gen1 import cohort, gen1_scene, save_scene


def build_scene():
    # This example's fixed traffic endpoints; models and UT read this metadata.
    scene = Scene(data={"experiment": {
        "ut_latitude_deg": 30.2741,
        "ut_longitude_deg": 120.1551,
        "ut_address": "192.0.2.2",
        "selection": "Hangzhou UT location; fixed before route calculation",
        "ground_station_source": "data/starlink/gateway-capacity/scale-sites-2026-11-30.json",
    }})
    stations = [dict(site, group=site["country_or_territory"]) for site in cohort()]
    return gen1_scene(scene, ("S4", "S5"), stations)


if __name__ == "__main__":
    save_scene(build_scene(), Path(__file__).parent)
