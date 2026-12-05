#!/usr/bin/env python3
"""Build the UT telnet-handover example.

    UT ──access1── S1 ─┐
       ──access2── S2 ─┼─ backbone ─ GS ─ ground1 ─ GR ─ ground2 ─ Server(telnetd)

The UT keeps a stable service address and three access links.  A satellite
switch changes the UT's default route and the label the GS pushes for that
/32 — nothing else.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import os
import sys

SCRIPT_DIR = Path(__file__).resolve().parent

from skyseed.ut.build import build, compile_to
from skyseed.ut.config import AccessLink, BackboneConfig, GroundConfig, Scenario, UTConfig
from skyseed.ut.mpls import plan_labels

SERVICE_ADDRESS = "192.0.2.10"
# 集中式 NAT：UT 的业务地址取自 TEST-NET-1（RFC 5737），刻意在地面网不可路由。
# 只有锚定 GS 知道怎么到达它，也由 GS 统一做源地址转换 —— 服务器因此只看到
# GS 的地面地址，加一个终端不需要改任何地面路由。
NAT_SOURCE = "192.0.2.0/24"
# 转换需要内核提供 nf_nat；`UT_NAT=0` 退回"地面侧直连业务地址"的拓扑，
# 用于内核不支持 NAT 的宿主机（例如 WSL2 默认内核没有 nf_nat）。
NAT_ENABLED = os.environ.get("UT_NAT", "1") != "0"

# 接缝①：卫星不是"被脚本点名"的，而是按仰角算出来的。
# 三个赤道轨道、相位相差 120°、周期 180 s —— 大约每分钟有一颗过顶，
# 演示时能看到服务星随时间变化，而协议链路不变。
ZONE_POINT = (0.0, 0.0)                     # 原点附近的地面终端
ORBITS = {
    "s1": {"altitude_km": 1200.0, "inclination_deg": 0.0, "period_s": 180.0,
           "phase0_deg": 0.0, "raan_deg": 0.0},
    "s2": {"altitude_km": 1200.0, "inclination_deg": 0.0, "period_s": 180.0,
           "phase0_deg": 120.0, "raan_deg": 0.0},
    "s3": {"altitude_km": 1200.0, "inclination_deg": 0.0, "period_s": 180.0,
           "phase0_deg": 240.0, "raan_deg": 0.0},
}
MIN_ELEVATION_DEG = 5.0
HYSTERESIS_DEG = 2.0
ASSIGNMENT_INTERVAL_S = 3.0

UT = UTConfig(
    node_id="ut1",
    service_address=SERVICE_ADDRESS,
    default_satellite="s1",
    links=(
        AccessLink("s1", "access1", "172.31.0.0/24", "172.31.0.2", "172.31.0.254"),
        AccessLink("s2", "access2", "172.31.1.0/24", "172.31.1.2", "172.31.1.254"),
        AccessLink("s3", "access3", "172.31.2.0/24", "172.31.2.2", "172.31.2.254"),
    ),
)

BACKBONE = BackboneConfig(
    network="backbone",
    prefix="10.2.0.0/24",
    gs_address="10.2.0.254",
    satellite_addresses={"s1": "10.2.0.11", "s2": "10.2.0.12", "s3": "10.2.0.13"},
)

GROUND = GroundConfig(
    network="ground1",
    prefix="10.9.0.0/24",
    gs_address="10.9.0.254",
    router_address="10.9.0.253",
    server_network="ground2",
    server_prefix="10.10.0.0/24",
    server_gateway="10.10.0.254",
    server_name="server",
    server_address="10.10.0.10",
    server_port=23,
)

SCENARIO = Scenario(ut=UT, backbone=BACKBONE, ground=GROUND,
                    stable_ground_link=True,
                    nat_source=NAT_SOURCE if NAT_ENABLED else None)
LABELS = plan_labels(UT.satellites)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(SCRIPT_DIR / "output"))
    parser.add_argument("--dumpfile")
    parser.add_argument(
        "--inject-bad-sig-on", default="",
        help="comma separated satellites whose HMAC key is deliberately wrong "
             "(fault injection for the signature rollback path)")
    args = parser.parse_args()

    broken = tuple(name.strip() for name in args.inject_bad_sig_on.split(",") if name.strip())
    emu = build(SCENARIO, LABELS, corrupt_key_for=broken,
                zone_point=ZONE_POINT, orbits=ORBITS,
                min_elevation_deg=MIN_ELEVATION_DEG,
                hysteresis_deg=HYSTERESIS_DEG,
                assignment_interval_s=ASSIGNMENT_INTERVAL_S)
    if args.dumpfile:
        emu.dump(args.dumpfile)
        return 0
    compile_to(emu, str(Path(args.output).resolve()))
    print("UT service address : {}".format(SERVICE_ADDRESS))
    print("anchor GS          : {} (stable_ground_link={})".format(
        SCENARIO.anchor, SCENARIO.stable_ground_link))
    print("GS NAT source      : {}".format(
        SCENARIO.nat_source or "off (ground side routes the service address directly)"))
    print("access links       : {}".format(", ".join(UT.satellites)))
    print("downlink labels    : {}".format(LABELS.download))
    print("uplink label       : {}".format(LABELS.upload))
    print("output             : {}".format(Path(args.output).resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
