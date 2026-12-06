#!/usr/bin/env python3
"""Create one static data veth per satellite to the anchor.

The compiled labels carry downlink traffic from the anchor to whichever
satellite currently serves the terminal.  Uplink traffic has no such plan: a
terminal's packet to a ground server would need a multi-hop IP route through a
moving ISL mesh.  A static per-satellite veth to the anchor gives every serving
satellite a stable next hop, so the only thing that changes at a handover is
the UT's access veth and the anchor's label -- which is exactly what the
experiment is meant to measure.
"""
import ctypes
import json
import os
import subprocess
import sys

CLONE_NEWNET = 0x40000000


def enter(pid):
    fd = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY)
    if ctypes.CDLL(None, use_errno=True).setns(fd, CLONE_NEWNET) != 0:
        raise OSError(ctypes.get_errno(), "setns failed")
    os.close(fd)


def run(*command):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("{}: {}".format(" ".join(command), result.stderr.strip()))


configuration = json.load(open(sys.argv[1], encoding="utf-8"))
anchor = configuration["anchor_pid"]
original = os.open("/proc/self/ns/net", os.O_RDONLY)
created = []
for index, (scene_id, pid) in enumerate(configuration["satellites"]):
    address = "10.98.{}.2".format(index)
    gateway = "10.98.{}.1".format(index)
    peer = "ssd{}".format(index)
    enter(pid)
    # A restarted deployment may retain a namespace; remove our own stale pair.
    subprocess.run(["ip", "link", "del", "ssd0"], capture_output=True)
    run("ip", "link", "add", "ssd0", "type", "veth", "peer", "name", peer,
        "netns", str(anchor))
    run("ip", "addr", "add", address + "/30", "dev", "ssd0")
    run("ip", "link", "set", "ssd0", "up")
    run("ip", "route", "replace", "10.150.13.0/24", "via", gateway, "dev", "ssd0")
    run("ip", "route", "replace", "10.150.13.0/24", "via", gateway, "dev", "ssd0",
        "table", "21331")
    created.append((scene_id, index))

enter(anchor)
for index, scene_id in enumerate(scene_id for scene_id, _ in created):
    peer = "ssd{}".format(index)
    address = "10.98.{}.1".format(index)
    run("ip", "addr", "add", address + "/30", "dev", peer)
    run("ip", "link", "set", peer, "up")

os.setns(original, CLONE_NEWNET)
mapping = {scene_id: index for index, (scene_id, _pid) in enumerate(created)}
with open("/out/mesh-map.json", "w", encoding="utf-8") as handle:
    json.dump(mapping, handle, indent=2)
print(json.dumps({"created": len(created), "anchor": anchor}), flush=True)
