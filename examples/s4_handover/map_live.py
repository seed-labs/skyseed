"""One InternetMap2 live view containing all manifest UTs."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import time

from skyseed import Scene, Deployment, load_plans
from tools.internet_map import InternetMap, ensure_image
from tools.internet_map.runtime import container_node

ROOT = Path(os.environ.get("SKYSEED_OUTPUT",
                           Path(__file__).resolve().parent / "output")).resolve()
project = os.environ.get("SKYSEED_PROJECT", "s5multi")
scene = Scene.load(ROOT / "scene/scene.scene")
build = json.loads((ROOT / "build.json").read_text())
manifest = json.loads((ROOT / "agents/manifest.json").read_text())
runs = sorted((ROOT / "runs").iterdir(), key=lambda path: path.stat().st_mtime)
if not runs:
    raise SystemExit("no run directory; start run_multi.py first")
run = runs[-1]
while not (run / "execution.jsonl").is_file():
    time.sleep(0.5)

deployment = Deployment(ROOT / "seed/deployment", project=project,
                        compose_file="docker-compose.runtime.yml")
# A previous live view may still own port 8080; this script is the single
# map owner for the run, so remove stale map containers before starting.
stale = subprocess.run(["docker", "ps", "-aq", "--filter", "label=skyseed.internet-map"],
                       capture_output=True, text=True).stdout.split()
if stale:
    subprocess.run(["docker", "rm", "-f", *stale], check=False, stdout=subprocess.DEVNULL)
# The multi-attachment map image is built once; ensure_image is a no-op when
# the local image already exists.
ensure_image()
positions = ROOT / "observations/map-positions.json"


def all_terminals(layout):
    nodes, attachments = {}, []
    total = len(manifest["uts"])
    for index, ut in enumerate(manifest["uts"]):
        terminal = json.loads((run / ut["ut_id"] / "terminal.json").read_text())
        container = json.loads(subprocess.check_output(
            ["docker", "inspect", terminal["ut_container"]]))[0]
        nodes[ut["ut_id"]] = {
            "name": ut["ut_id"], "role": "UT", "group": "UT",
            "x": layout["ut"]["x"] + (index % 2) * 190,
            "y": layout["ut"]["y"] + ((index // 2) - ((total + 1) // 2 - 1) / 2) * 120,
            "location": "{:.4f}, {:.4f}".format(ut["latitude_deg"], ut["longitude_deg"]),
            "identity_address": ut["service_address"], "zone": ut["zone"],
            "ground_stations": terminal["ground_ips"],
            **container_node(container),
        }
        attachments.append({
            "node": ut["ut_id"],
            "file": "{}/attachment-state.json".format(ut["ut_id"]),
            "field": "node",
            "local": {"interface": "ssut{}".format(index + 1),
                      "address": "169.254.{}.2/30".format(11 + index),
                      "mac": "02:53:00:00:{:02x}:02".format(11 + index)},
            "remote": {"interface": "ssut{}".format(index + 1),
                       "address": "169.254.{}.1/30".format(11 + index),
                       "mac": "02:53:00:00:{:02x}:01".format(11 + index)},
        })
    return nodes, attachments


with ExitStack() as stack:
    stack.enter_context(InternetMap(
        scene, deployment, load_plans(ROOT / "plans/physical/bpf.plan"),
        run, zones=build.get("routing", {}).get("associations"),
        extra=all_terminals,
        positions=positions if positions.is_file() else None, port=8080))
    print("{}-UT live: http://localhost:8080/pro/map".format(len(manifest["uts"])), flush=True)
    while True:
        time.sleep(60)
