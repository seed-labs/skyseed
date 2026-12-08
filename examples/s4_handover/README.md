# S4: build, inspect and run

[中文](README.zh-CN.md)

S4 is the reference configuration for this configurable handover example.
The default workflow builds 348 S4 satellites, 32 GS and 732 global zones, precomputes
600 seconds of BPF label forwarding, then attaches a temporary UT for manual
communication and observation of handovers and a 60-second regional GS outage.

| File | Main calls | Artifacts |
|---|---|---|
| [scene.py](scene.py) | Create and save Scene | `output/scene/scene.scene` |
| [emu.py](emu.py) | SEED configuration, dump/render/compile, image-build Tool | `output/seed/` |
| [simu.py](simu.py) | P&C, model registration, two plan streams, Compiler; save optional drawing data | `output/plans/`, `observations/`, `build.json` |
| [view.py](view.py) | Standard Tools read saved files and export layer views | `output/views/`, `index.html` |
| [map.py](map.py) | Rebuild the runtime map on demand | Shared `skyseed-internet-map` image |
| [run.py](run.py) | Deployment, Runner, temporary UT and InternetMap | `output/runs/run-timestamp/` |

`SHELLS = ("S4",)` in `scene.py` selects the [parameter presets](../../data/README.md).
Use `("S5",)` or `("S1", "S2", "S3")` to reuse this workflow without copying another
example. Each complete preset goes to `Scene.create_shell`, including S5's nonuniform
RAAN and phase parameters. Custom geometry also belongs here. GS use individual site
records, and subsequent stages share the saved `.scene`.
The manual's specific times and paths refer to S4.

Complete [development setup](../../README.md#installation) first. If the local `skyseed`
shortcut is configured, use it to enter the environment and checkout. If an existing environment cannot import
`tools.internet_map`, run `python -m pip install -e ./tools` once from the repository root.

For live execution, also complete the [host requirements](../../docs/usage.md#runtime-requirements):
local Linux Docker Engine/Compose, privileged-container access and the BPF compiler/libraries.
The first map build downloads `node:22-slim` and npm/pnpm dependencies inside Docker;
S4 also pulls an etcd image on first use. The adapted map source ships with SkySEED.
Port 8080 must be free. On a remote Linux host, forward it with
`ssh -L 8080:localhost:8080 USER@HOST` before opening the page locally.

From the repository root in the development environment:

```bash
cd examples/s4_handover
python scene.py
python emu.py
python simu.py
python view.py
# After inspecting the plans, run the real network when needed:
python run.py
```

`simu.py` prints each stage and each 60-second planning interval as it runs.
Interval bounds are simulation time; `elapsed` reports actual computation time.
`view.py` opens `output/index.html`. Link and Network show the full timeline and load each range on demand. Choose a single plan in **Range** to inspect it.
`run.py` builds a missing map image. Run `python map.py` to rebuild after editing the map code.

View starts no containers or P&C. Repeating it only reads
artifacts and renders pages. Run starts the real network; repeated runs reuse
plans. Requirements are in [Runner](../../src/skyseed/runner/README.md).
Scene changes require matching artifacts. Stop the experiment, retain any manual records you need
from `output/runs`, then clear the old example output and rebuild from `scene.py`.
For offline viewer changes alone, run `python view.py` against the existing plans. The map generates regions from orbit, satellite and GS counts;
positions remain fixed during a run. Larger constellations require zoom/search and
more planning/runtime resources. Check coverage, handover timing and hop counts in
the new scene; the default S4 walkthrough does not establish those for S5 or multiple shells.

[Manual tests, handover observations and shortcuts](MANUAL.md). Runs repeat by default; Ctrl+C cleans up.
Run starts the network and SEED InternetMap2. Open http://localhost:8080/pro/map to enter containers and observe traffic.
You can also enter this example directory and execute `python run.py` directly.

## Public interfaces and example extensions

Imports from `skyseed` and `seedemu` are public interfaces.
`tools.deployment.build_images` and `tools.observation.plan_views` are independently
usable repository Tools. [experiment/](experiment/README.md) contains helpers,
with no second Simu/Run workflow:

- The [runtime map](../../tools/internet_map/README.md) lives in tools. Set `SHOW_MAP = False` in `run.py` to disable it. `map_store.py` owns the run’s etcd service and `ut/map.py` supplies UT display data.
- `ut/`: temporary access and the GS's UT prefix classifier.
- `perturbation.py`: circular regional GS outage Model.
- `configuration.py`, `observation/`: settings summary and offline plan navigation.
- `console.py`, `repetition.py`: runtime status and repeated saved plans.

The main entries show registration and attachment explicitly.
`list(generate_*_plans(...))` consumes the iterators to carry out planning requests.
`timedelta(seconds=60)` sets each planning request's duration.
Python's `with` manages resources, releasing InternetMap, UT, Runner and deployment in that order.

## Saved artifacts and Tools

```python
from tools.observation.plan_views import write_link

write_link(
    scene_file, base_link_file, execution_link_file,
    context=observation_file, output=view_directory,
)
```

Scene can be inspected directly. Link/Route globe views also need positions;
candidate/service decisions need optional observations. Simu explicitly calls
`save_context` during calculation to preserve these facts. Viewing them later
never reruns models. Observation JSON is for display; `.plan` files remain the
reusable plans. Physical shows position/candidate snapshots; Compiler shows the
backend PhysicalPlan. See [observation Tools](../../tools/observation/README.md).

```text
output/
  scene/scene.scene
  seed/{emulator.bin,deployment/}
  plans/{logical/,physical/bpf.plan}
  observations/plans.json        # Geometry and optional model observations
  build.json                     # Example experiment settings
  views/{scene,physical,link,network,compiler}/
  runs/run-timestamp/             # Execution, attachment state and diagnostic logs
  index.html
```

[Experiment notes](experiment/README.md) explain configuration, packet paths,
perturbation and manual observation.

## Demonstration window

The 25° ground elevation mask leaves the Hangzhou Zone without service in the original ten minutes. The demo now starts at 2015-01-01 00:44:30 UTC with the same UT, GS and orbital epoch. Its plan includes six handovers. For a different shell or moving UT, check your generated `output/build.json` and `output/observations/handover-times.md`. The example outage is relative to the first plan. [Change history](../../CHANGELOG.md).
