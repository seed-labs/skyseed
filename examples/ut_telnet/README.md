# UT telnet handover

One user terminal (UT) reaches the ground network through a satellite while the
**serving satellite keeps changing**, and a telnet session survives every switch.

This is the first runnable stage of the UT access model: prove that a handover
changes *one label and one route*, not the session.

## Topology

```text
                    ┌── access1 ── S1 ─┐
   UT (192.0.2.10) ─┼── access2 ── S2 ─┼── backbone ── GS ── ground1 ── GR ── ground2 ── Server
                    └── access3 ── S3 ─┘                      (telnetd)
```

- **UT** holds all three access links at once; its service address `192.0.2.10/32`
  lives on a dummy interface and does not move with the links.
- **S1/S2/S3** are MPLS edges: downlink they hand the packet to the UT's access
  link by label, uplink they push a label selected by source address + ingress.
- **GS** is the ground anchor: it keeps one `encap mpls` route for the UT's `/32`,
  and the label decides which satellite currently serves the terminal.
- **Server** runs `busybox telnetd`; it is the endpoint of the session.

## One switch changes two things

```text
UT : ip route replace default via <new satellite access addr> dev <new access link> src 192.0.2.10
GS : ip route replace 192.0.2.10/32 encap mpls <new label> via <new satellite backbone addr> dev backbone
```

| satellite | downlink label (pushed by GS) | uplink label (pushed by satellite) |
|---|---|---|
| s1 | 1000 | 2000 |
| s2 | 1001 | 2000 |
| s3 | 1002 | 2000 |

The uplink label is deliberately shared: with a single anchoring GS it carries no
distinction, but the shape is kept so a second GS needs no redesign.

## Fixed GS anchor + centralised NAT

Two settings in the scenario are not defaults but preconditions of the model:

```python
Scenario(..., stable_ground_link=True, nat_source="192.0.2.0/24")
```

- **`stable_ground_link`** — one zone anchors on the same GS for the whole run. A
  handover changes the label it pushes, never the anchor, so the ground side
  never re-learns where a zone lives. This is also the precondition for putting
  translation on a single node.
- **`nat_source`** — the service address comes from `192.0.2.0/24` (RFC 5737) and
  is intentionally unroutable on the ground side. The GS translates it on egress:

  ```text
  iptables -t nat -A POSTROUTING -s 192.0.2.0/24 -o ground1 -j MASQUERADE
  ```

  The server therefore sees the GS's `10.9.0.254`, and adding a terminal never
  changes a ground route. The rule is checked with `-C` before it is added, so a
  container restart does not stack duplicates.

With NAT on, the ground router holds **no** route to `192.0.2.10`. If such a
route exists, translation is not in effect and the return path is going direct.

Verify what the server sees:

```bash
docker exec as2h-server-10.10.0.10 busybox netstat -tn | grep ':23\|:9000'
# foreign address should be 10.9.0.254 (the GS), not 192.0.2.10
```

### Kernel requirement and the `UT_NAT=0` fallback

Translation needs `nf_nat` in the kernel. **The default WSL2 kernel has none** —
measured on this host, all three targets fail:

```text
Warning: Extension MASQUERADE revision 0 not supported, missing kernel module?
iptables v1.8.10 (nf_tables): RULE_APPEND failed (No such file or directory)
```

`SNAT` and `REDIRECT` fail the same way and `modprobe xt_MASQUERADE` has no module
directory to load from. This is a host-kernel limitation, not a configuration
problem: inside the container no capability or privilege fixes it.

On such a host build with:

```bash
UT_NAT=0 python3 build_network.py     # prints: GS NAT source: off
```

The GR then keeps `192.0.2.10/32 via GS`, the return path uses that route, and the
server sees the UT's service address instead. **Access, registration, switching
and MPLS labels are identical** — only "who does the server see" differs. On a
kernel with `nf_nat` the default mode works unchanged.

## M0 and M1 are mutually exclusive

- **M0** (`demo.sh`) — the harness rewrites routes with `ip route` / `ip -f mpls`.
- **M1** (`demo_m1.sh`) — the three agents own the data plane and drive the switch
  through the protocol.

Running M0 against a live M1 deployment makes both of them write the same data
plane. Measured: a scripted switch while the agents were active lost **250 packets
in a single window**, versus 0 for either mode alone. `demo.sh` therefore refuses
to start when it finds agent processes, and says what to do:

```text
检测到 M1 agent 仍在运行: hnode_2_ut1 rnode_2_gs rnode_2_s1 rnode_2_s2 rnode_2_s3
拒绝运行：M0 的脚本切换会和 M1 agent 抢数据面，实测会造成整窗口丢包。
  · 想跑协议驱动切换（M1）：sh demo_m1.sh
  · 坚持跑本次脚本切换（M0）：M0_AGENTS=stop sh demo.sh
```

`M0_AGENTS=stop` kills the agents on UT/GS/satellites for the run; afterwards
restore M1 with `docker compose -p ut restart`.

## Run

```bash
# 1. compile (writes output/docker-compose.yml)
UT_NAT=0 python3 build_network.py      # drop UT_NAT=0 on a kernel with nf_nat

# 2. build and start
cd output && docker compose -p ut up -d --build && cd ..

# 3a. protocol-driven switching (the M1 baseline)
PYTHON=<venv>/bin/python sh demo_m1.sh

# 3b. scripted switching (M0; refuses while M1 agents run)
M0_AGENTS=stop sh demo.sh
# counterexample: old satellite withdraws delivery before the UT moves
MODE=counterexample M0_AGENTS=stop sh demo.sh
```

Both demos wait for the collectors to produce samples and for the telnet session
to receive its first echo before the first switch. Starting on a fixed `sleep` was
what produced "unknown loss" windows (`?`): with no sample before the window
opened, loss is undefined rather than zero.

## Criteria (bidirectional and measurable)

The session is **bidirectional**: the UT sends `MSG<n>` every 400 ms and the
server echoes each line as `ACK MSG<n>`, so every ACK proves the uplink *and* the
return path. Two more criteria do not depend on telnet negotiation:

- **raw TCP round trip** — `PING <seq>` every 100 ms, `PONG <seq>` expected within
  1 s; the client matches on `seq` so a late reply cannot cascade;
- **interaction at the switch instant** — one `TOKEN<k>` is injected per handover
  and must come back echoed: 5 switches = 5 TOKENs, 1:1.

The UT also pings at 100 ms while all three access links capture, and `analyze.py`
computes loss and recovery per window.

## Measured on this branch (M1, 5 switches)

Window boundaries come from the agent log (`prepare_sent` → `switched` + 500 ms);
the numbers are measured, not estimated.

| # | target | window | loss | recovery | window packets s1/s2/s3 |
|---|---|---|---|---|---|
| 1 | s2 | 4.23 s | 0 | 20 ms | 31 / 8 / 0 |
| 2 | s3 | 3.50 s | 0 | 26 ms | 0 / 31 / 8 |
| 3 | s1 | 3.50 s | 0 | 2 ms | 8 / 0 / 31 |
| 4 | s2 | 3.50 s | 0 | 70 ms | 30 / 9 / 0 |
| 5 | s3 | 3.50 s | 0 | 56 ms | 0 / 30 / 9 |

- ICMP: **0 lost packets in all five windows**, recovery **2–70 ms** (an earlier
  run of the same code measured 10–84 ms; both are far inside the 600 ms budget).
- Bidirectional telnet: **60/60 ACK**, **5/5 TOKEN**.
- Raw TCP: **637/637 PONG, 0 timeouts**, round trip 0.2 / 0.4 / 0.7 ms (min/avg/max).
- Overall: `双向连续性: 通过；切换窗口: 通过；裸 TCP 往返: 通过`.

## Two implementation details worth remembering

**1. `rp_filter` drops the first packet.** The UT's source address `192.0.2.10` is
not routable inside the access network (deliberately: the service address does not
enter the IGP). A satellite with strict/loose reverse-path checking considers the
source unreachable and drops the packet — ARP works, ping does not, and the
backbone interface sees nothing. Every forwarding node must set
`conf/*/rp_filter` to 0.

**2. The service address must not enter the IGP.** Once four candidate nodes hold
the same service address and it is advertised, plain IP routing computes a path by
itself and label switching stops meaning anything.

## Known limitations (M1)

| Limitation | Effect | Note |
|---|---|---|
| Satellite "cancelled handover" list is **in memory only** | lost on restart; a late DRAIN_NOTICE could be accepted and trigger draining | accepted for M1; startup logs `cancelled_list=in-memory` |
| **Single-UT assumption** | the traffic self-check uses interface counters (`rx_bytes`), so a second terminal's traffic would be counted | per access network M1 has one UT; multi-UT needs per-source accounting |
| Dual-path probe is **synchronous** | the receive loop pauses during PREPARE (up to ~2 s) | acceptable with one in-flight handover and T ≥ 3 s; multi-UT needs a timer-driven async probe |
| `REBINDING` is only a state placeholder | a dead link does not re-register automatically | the full flow belongs to M3 |

## Where the code lives

The runtime is a real package, not example code: `src/skyseed/ut/` (scenario,
label plan, builder, and the three agents), documented in
[its module README](../../src/skyseed/ut/README.md). This directory holds only the
demo harness and the measurement scripts.
