#!/usr/bin/env python3
"""Create per-UT static data veths between serving satellites and anchors.

Each UT gets one veth on each satellite that can serve it, plus its own
anchor-side interface.  The UT access veth still moves at every handover; this
mesh only gives the ground-to-terminal direction a stable next hop.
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
links = configuration["links"]
original = os.open("/proc/self/ns/net", os.O_RDONLY)
for link in links:
    enter(link["sat_pid"])
    subprocess.run(["ip", "link", "del", link["sat_iface"]], capture_output=True)
    run("ip", "link", "add", link["sat_iface"], "type", "veth",
        "peer", "name", link["anchor_iface"], "netns", str(link["anchor_pid"]))
    run("ip", "addr", "replace", "{}/30".format(link["sat_address"]), "dev", link["sat_iface"])
    run("ip", "link", "set", link["sat_iface"], "up")
    for prefix in link["routes"]:
        run("ip", "route", "replace", prefix, "via", link["anchor_address"],
            "dev", link["sat_iface"])
        run("ip", "route", "replace", prefix, "via", link["anchor_address"],
            "dev", link["sat_iface"], "table", "21331")

anchor_links = {}
for link in links:
    anchor_links.setdefault(link["anchor_pid"], []).append(link)
for anchor_pid, entries in anchor_links.items():
    enter(anchor_pid)
    for link in entries:
        run("ip", "addr", "replace", "{}/30".format(link["anchor_address"]),
            "dev", link["anchor_iface"])
        run("ip", "link", "set", link["anchor_iface"], "up")

os.setns(original, CLONE_NEWNET)
mapping = {}
for link in links:
    mapping.setdefault(link["ut"], {"pool": link["pool"], "links": {}})["links"][
        link["scene_id"]] = {
            "iface": link["anchor_iface"],
            "gateway": link["sat_address"],
        }
with open("/out/mesh-map.json", "w", encoding="utf-8") as handle:
    json.dump(mapping, handle, indent=2)
print(json.dumps({"links": len(links), "uts": len(mapping)}), flush=True)
