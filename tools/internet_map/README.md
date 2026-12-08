# Runtime map

[中文](README.zh-CN.md) · [S4 manual](../../examples/s4_handover/MANUAL.md) · [Frontend data sources](../../docs/visualization/README.md)

Open [InternetMap2](http://localhost:8080/pro/map) during the experiment. Click a node for interface details or double-click for a terminal. Filter and Log use SEED's packet capture. Select a GS or satellite to watch its Zones. Their service edges follow adopted local delivery rules.

The six-shell distributed example holds the prepared first frame at time zero. Click **开始** or enter `start` in the console to start both VM clocks together. After a resident experiment drains, the map and the console offer the same actions. **重跑一轮** prepares the first frame and runs one full cycle. **回到初始状态** restores the along-track backbone and waits.

Satellite rings are grouped by constellation and shell. Ground stations are grouped by country or region when present in the Scene, falling back to their station group. The Gen1 two-shell example uses the dated 205-site inventory. Its status panel reports sampled host CPU and memory, along with separate cgroup totals for the satellite and ground-station containers and the Runner helper. One CPU core corresponds to full use of one logical CPU over the sample window.

For replays that open a fresh clock each cycle, supply the period and `clock_per_cycle=True`. The viewer holds time at zero during restoration, advances on the Runner clock receipt and holds the final second after drain. The first cycle indexes the timed operations, with a separate entry for the boundary delta.

In the map-wide Filter, enter `all` and click Submit to capture with `not ip6`. IPv4, ARP and MPLS traffic can then light up the map. You can also enter a tcpdump expression such as `ip6`, or clear the field and submit to stop capturing.

```python
from skyseed import Runner
from tools.internet_map import InternetMap, ensure_image

ensure_image()
with deployment, Runner(iter(plans), deployment, output=run_dir, store=store) as runner:
    with InternetMap(scene, deployment, plans, run_dir, store=store):
        runner.run()
```

Supply a finite, re-iterable collection of physical plans in Runner order. Enter the map after deployment and Runner preparation. The context owns its container. The default port is 8080. Pass the same Store to watch the run's etcd event namespace, or omit it to follow the Runner's local execution journal incrementally.

| Display | Source |
|---|---|
| Fixed satellite rings and GS groups | Scene membership |
| Container identities | A startup inventory joined by Scene ID, including deployed nodes absent from plans |
| Links, interface names, addresses and directional properties | Successful link receipts joined to compiled targets and instructions |
| Node details | Docker state and interfaces of the selected container, refreshed when its links appear or disappear |
| Zone service | Optional GS associations and each satellite's adopted local delivery rules |
| Satellite coordinates | Optional saved ECEF samples at or before the displayed cycle time |
| Packet log | Container tcpdump sessions on a single host or VM-local libpcap streams in a distributed deployment, with manual JSONL download |

At planning time, `zone_associations(scene, routing_model)` returns associations for the default GZ model and its subclasses and an empty mapping for other models. Save these and pass them as `zones` when starting the map. UT, zones and `positions` are optional. S4 supplies a separate [UT bridge](../../examples/s4_handover/experiment/ut/map.py). A repeating experiment passes the initial cycle, one cycle including the wraparound operations, and the period in seconds.

## Source and image

- `layout.py` owns the fixed regions. `runtime.py` joins deployment and compiler data and manages the map container.
- `app/backend/receipts.js` follows receipts. `state.js` maintains the topology and revision history. `skyseed.js` serves state and on-demand node details.
- `app/frontend/src/skyseed.mjs` owns graph interaction and watched Zones. `capture.mjs` maps packet observations to interfaces and links.
- The adapted [SEED InternetMap2 source](https://github.com/seed-labs/seed-emulator/tree/80433bf813c8f9be23d4d9c7c9f7c914b5132da9/tools/InternetMap2) and [upstream license](app/LICENSE.txt) are in `app/`. `build_image()` builds the local `skyseed-internet-map` image from this directory. After editing the app, run `python map.py` in S4. Different scenes and plans share the image.

The service uses Linux host networking, binds HTTP to loopback, and mounts the run's inputs read-only. The Docker socket provides terminals, capture and on-demand inspection. Browsers receive a snapshot on connection and then subscribe to ordered updates. Reopen the node details to inspect manual interface changes.

Resident sessions with manual controls add **Run one cycle** and **Return to the within-orbit backbone**. Requests go to the session inbox and run at a drained boundary. The backbone state keeps the physical links to the preceding and following satellites in the same orbit. Returning to it removes ground links, lateral links and service routes. A single cycle stays at its final topology until the next request. The viewer mounts only the control inbox writable.

The distributed viewer supplies a verified container inventory and
one forwarded Docker Unix socket per engine. Container identity determines
which engine serves the terminal and interface inspection. A map-wide filter opens
one passive libpcap handle per experiment namespace. Each VM shares one tcpdump
decoder and one SSH stream across its nodes. Wait for **Capture ready** before
sending traffic. Packet recording keeps individual observations. Link flashes that arrive within 24 ms share one graph update. Clear the Filter and submit it to release the captures. The
coordinator merges the workers' receipts into the clock of the control host.

[Visualization API](../../docs/visualization/README.md) documents Compose labels, the live event stream and on-demand node queries.
