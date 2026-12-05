# UT access (M1)

One user terminal keeps a stable service address while the satellite serving it
changes. A switch is two configuration changes — the UT's default route and the
label the anchor GS pushes for the terminal's `/32` — and nothing else.

This package is the access model, its label plan, and the three container
agents that drive the switch protocol. It is not a general mobility layer: the
assignment seam decides *which* satellite, this package decides *how* the
network follows it.

## Layout

| Module | Owns |
|---|---|
| `config.py` | Scenario data: UT, access links, backbone, ground side, anchor and NAT settings. Plain data, no SEED import. |
| `mpls.py` | Label plan: one downlink label per satellite, one shared uplink label. |
| `handover.py` | The commands a switch consists of, keyed by node role. |
| `build.py` | Turns a scenario into a SEED emulator. The **only** module that imports SEED. |
| `configs.py` | Per-node agent configuration, one shared HMAC key, label index with conflict checks. |
| `geometry.py`, `assignment.py` | Seam ①: which satellite currently serves the zone, from elevation with hysteresis. |
| `routing.py` | Static GZ/MPLS path selection used by the agents. |
| `protocol.py`, `transport.py`, `signing.py`, `logfmt.py` | Message formats, retrying transport, permit signatures, one log line format. |
| `agents/` | `ut_client.py`, `sat_agent.py`, `gs_service.py` — the M1 state machine. |

## Contracts

- **Flat imports in the container.** The package directory is bind-mounted at
  `/opt/skyseed-ut` and started with `PYTHONPATH=/opt/skyseed-ut`, so agents
  import `protocol`, not `skyseed.ut.protocol`. A relative import passes the
  unit tests and kills the agent at container start; `tests/ut/test_flat_imports.py`
  closes that gap by importing each module the way the container does.
- **One anchor GS** (`Scenario.stable_ground_link`, default on). A handover
  moves the label, never the anchor: the ground side never re-learns where a
  zone lives.
- **Centralised NAT** (`Scenario.nat_source`). The UT's service address is
  intentionally unroutable on the ground side; the anchor GS masquerades that
  prefix towards the ground interface, so a server sees the GS's public address
  and adding a terminal never touches a ground route. `Scenario` rejects a
  service address outside the translated prefix — otherwise the first reply has
  nowhere to go, far from the real cause.
- **Labels are local to the GS.** Downlink labels must be unique per satellite;
  the uplink label is deliberately shared. `configs.label_index` enforces both.
- **No absolute instants in configuration.** `activate_at` is decided per
  handover by the GS and travels inside the signed permit.
- **Permits are signed** with HMAC-SHA256 over `handover + service_address +
  activate_at`. A satellite that cannot verify refuses to prepare; M1 accepts no
  unsigned permit.

## Checks

- `tests/ut` — unit tests for the scenario, labels, protocol, transport,
  signing and all three agents.
- `examples/ut_telnet` — the runnable single-UT demo, with measured handover
  results and the F1 rollback injections.
