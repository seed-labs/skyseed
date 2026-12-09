"""Probe bootstrap under the official 25-degree ground-elevation floor.

Run from examples/s4_handover with SKYSEED_OUTPUT pointing at a generated S5
scene.  It uses the same physical snapshot as simu.py, but asks for 25-degree
satellite and anchor visibility.
"""
import os
from datetime import timedelta
from pathlib import Path

from skyseed import Scene, PlanningControl
from experiment.ut.bootstrap import best_anchor, best_satellite

ROOT = Path(os.environ.get("SKYSEED_OUTPUT", "output"))
scene = Scene.load(ROOT / "scene/scene.scene")
physical = PlanningControl(scene).get_layer("physical-layer")
epoch = scene.get_shells()[0].epoch
uts = scene.data["experiment"]["uts"]


def probe(ut, stamp):
    ranked = best_satellite(scene, physical, stamp, latitude=ut["latitude_deg"],
                            longitude=ut["longitude_deg"], minimum_deg=25.0)
    for elevation, satellite in ranked:
        try:
            anchor, anchor_elevation, distance = best_anchor(
                scene, physical, stamp, satellite, minimum_deg=25.0)
        except ValueError:
            continue
        return {"satellite": satellite, "ut_elevation_deg": round(elevation, 2),
                "anchor_gs": anchor, "anchor_elevation_deg": round(anchor_elevation, 2),
                "distance_km": round(distance / 1000, 1)}
    raise ValueError("no satellite/anchor pair at or above 25 degrees")


for label, stamp in (("epoch", epoch), ("old common +4140 s", epoch + timedelta(seconds=4140))):
    print("==", label, stamp.isoformat())
    for ut in uts:
        try:
            print(ut["ut_id"], probe(ut, stamp))
        except ValueError as error:
            print(ut["ut_id"], "FAIL:", error)
