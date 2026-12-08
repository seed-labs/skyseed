# Two-shell Starlink Gen1 visualization example

[中文](README.zh-CN.md) · [Visualization API](../../docs/visualization/README.md)

This example combines the complete S4 (348 satellites) and S5 (172 satellites) shells of `Starlink-Gen1`, a dated selection of 205 gateways, 732 logical Zones and a Hangzhou UT. The live map groups satellites by constellation, shell and orbital plane, and stations by country or territory. The 726 selectable nodes exclude infrastructure containers.

Use the [standard setup](../../README.md). From this directory run:

```bash
python scene.py
python emu.py
python simu.py
python run.py
```

For static layout, the generated `output/seed/deployment/docker-compose.yml` is available after `emu.py`. For offline plan views run `python view.py` after `simu.py`. The live UI and a custom WebSocket client can use port 8080 when the map is ready. For a remote host, forward that port. Open `http://localhost:8080/pro/map`, select a satellite or a GS, or double click the UT for its terminal. Use the GS IPs in the UT detail panel. Ctrl+C stops the example and releases its containers.

The Python entry scripts import the shared implementation from the sibling S4 example and write to this example’s `output/`. Run the examples one at a time on the same engine. The shared ten-minute window starts at 2015-01-01 00:44:30 UTC; the example regional outage runs at 180–240 seconds relative to that start. See the [S4 walkthrough](../s4_handover/README.md).
