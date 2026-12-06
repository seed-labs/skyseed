"""Install the M1 agent runtime into SEED node images.

The runtime is copied at image-build time rather than bind-mounted: a node is
started by ``docker compose`` and its agent by ``docker exec``, so the image must
already contain ``/opt/skyseed-ut`` and a Python interpreter.  Agent
configuration is *not* baked in -- it is generated after planning and injected
into ``/etc/ut/agent.json`` at run time.
"""
from __future__ import annotations

import os
from pathlib import Path

import skyseed.ut

AGENT_DIR = "/opt/skyseed-ut"
# Flat modules imported by the three agent scripts in the container.
RUNTIME_FILES = (
    "protocol.py",
    "transport.py",
    "signing.py",
    "logfmt.py",
    "assignment.py",
    "geometry.py",
)
AGENT_FILES = (
    "agents/ut_client.py",
    "agents/gs_service.py",
    "agents/sat_agent.py",
)
DEFAULT_PACKAGES = ("python3-minimal", "iputils-ping", "iptables")


def _apt(node, packages: tuple[str, ...]) -> None:
    """Install packages from the Aliyun mirror (the upstream one is unusable here)."""
    if not packages:
        return
    node.addBuildCommand(
        "sed -i 's|http://archive.ubuntu.com/ubuntu/|https://mirrors.aliyun.com/ubuntu/|g; "
        "s|http://security.ubuntu.com/ubuntu/|https://mirrors.aliyun.com/ubuntu/|g' "
        "/etc/apt/sources.list /etc/apt/sources.list.d/ubuntu.sources 2>/dev/null || true"
    )
    node.addBuildCommand(
        "apt-get update && apt-get install -y --no-install-recommends " + " ".join(packages)
    )


def install(node, *, packages=DEFAULT_PACKAGES) -> None:
    """Copy the flat agent runtime and install its small package set.

    ``python3-minimal`` is enough for the agents (socket/json/time/subprocess).
    ``ping`` is used by the satellite's candidate probe and ``iptables`` by the
    GS NAT instruction; both are small and avoid a second image variant.
    """
    if os.environ.get("SKYSEED_UT_SKIP_PACKAGES") != "1":
        _apt(node, packages)
    source = Path(skyseed.ut.__file__).resolve().parent
    for relative in (*RUNTIME_FILES, *AGENT_FILES):
        node.importFile(str(source / relative), AGENT_DIR + "/" + relative)


def apt_only(node, packages=DEFAULT_PACKAGES) -> None:
    """Install packages without copying the runtime (for the UT's host image)."""
    _apt(node, packages)
