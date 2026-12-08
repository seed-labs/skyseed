# Connecting a visualization client

[中文，含可执行 JS 示例](README.zh-CN.md) · [Two-shell Gen1 example](../../examples/gen1_multishell/README.md)

Run the example through `scene.py`, `emu.py`, `simu.py`, then `run.py`. The bundled client at `http://localhost:8080/pro/map` uses the same WebSocket as an external client, `ws://localhost:8080/api/v1/skyseed/stream`. For a remote engine, forward port 8080 from the experiment host.

## Static inventory

Read service labels in `output/seed/deployment/docker-compose.yml` or use the live snapshot's `state.nodes[id].labels`. Each field below has the prefix `org.seedsecuritylabs.seedemu.meta.skyseed.` and a string value. Use `skyseed.display_name` under the SEED metadata namespace for the Scene's human-readable name; a custom SEED `displayname` remains available if its author supplies one.

| Nodes | Fields |
|---|---|
| All | `scene_id` joins nodes, link endpoints and packets. `scene_kind` distinguishes `satellite`, `ground_station` and the example's runtime-only `ut` |
| Grouped satellites | `constellation_id`, `shell_id`, `orbit_id`, one-based numeric `orbit_slot`. The constellation in both examples is `Starlink-Gen1` |
| Ground stations | `country_code`, `country_or_territory`, `group_id` when available; `latitude_deg`, `longitude_deg`, `elevation_m` |

The runtime container ID is `state.nodes[id].container`. For offline orbital geometry use `output/scene/scene.scene`.

## Runtime protocol v1

The first frame is `{type:"snapshot",version:1,run_id,seq,state}`. Replace your graph with `state.nodes`, `state.links` and `state.zones`. A link has an opaque `id` and two `ends`, each carrying `node,name,mac,addresses,up,parameters`. Subsequent `{type:"events",run_id,events:[...]}` frames carry ordered changes. Apply all changes in sequence even when batching screen updates. On reconnect, rebuild from the new snapshot. Past packets are not replayed.

Each event contains `seq` (publication order), `cycle` (one-based), `sim_time_ms` (cycle clock) and `observed_at` (UTC ISO timestamp from execution or capture). An asynchronous capture result can arrive later than its timestamp. The separate `clock` frame reports phase, elapsed and cycle time, UT service and optional host resources about once per second.

| Event | Fields and interpretation |
|---|---|
| `link.add`, `link.update` | Upsert the complete `link` under `link_id` |
| `link.remove` | Delete `link_id` |
| `zone.update` | Replace this `zone_id`'s list of `serving` satellites |
| `ut.attachment` | Set `node_id`'s serving satellite to `serving` (nullable) |
| `phase` | New Runner `phase` |
| `packet` | `node_id, interface, link_id, text` with a tcpdump summary. Unresolved interface and link fields can be null |

Send `{"type":"node.get","request_id":"n1","node_id":"ut"}`. The matching `node.details` reply contains the running container's state and interfaces (name, kernel index, MAC, addresses and UP flag) plus optional ECEF `position_m` and UTC `position_time`. Use topology state for peers and Zone service, which reflects adopted delivery rules. The detail API does not export complete BPF forwarding tables. The existing HTTP `GET /api/v1/skyseed/node/{encoded_id}` and SEED terminal interfaces are also available.

Send `{"type":"capture.set","request_id":"c1","filter":"not ip6"}` to set the shared capture filter. The reply is `capture.status` with `currentFilter` and `nodes`. Submit an empty filter to stop capture. A failed request returns `error` with `request_id` and `message`. [Service](../../tools/internet_map/app/backend/live-stream.js) · [Frontend adapter](../../tools/internet_map/app/frontend/src/live.mjs)
