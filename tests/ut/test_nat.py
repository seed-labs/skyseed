"""Fixed GS anchor and centralised NAT.

Two properties are load-bearing for the delivery model and are easy to lose
silently:

* the UT's zone always anchors on the same GS (a handover moves the label, not
  the anchor), so the ground side never re-learns where a zone lives;
* the anchor GS translates the UT's service prefix, so a server sees the GS's
  public address and adding a terminal never touches a ground route.
"""

from __future__ import annotations

import pytest

from skyseed.ut.build import snat_commands, _configure_ground_router
from skyseed.ut.config import AccessLink, BackboneConfig, GroundConfig, Scenario, UTConfig
from skyseed.ut.configs import build_configs
from skyseed.ut.mpls import plan_labels

SERVICE = "192.0.2.10"
NAT = "192.0.2.0/24"


class RecordingNode:
    """Just enough of a SEED node to capture what the builder installs."""

    def __init__(self):
        self.files = {}
        self.commands = []

    def setFile(self, path, content):
        self.files[path] = content

    def appendStartCommand(self, command, fork=False):
        self.commands.append(command)

    def addBuildCommand(self, command):
        self.commands.append(command)

    def importFile(self, local, remote):
        pass

    def addSharedFolder(self, local, remote):
        pass


def make_scenario(*, nat_source=NAT, service=SERVICE):
    ut = UTConfig(
        node_id="ut1",
        service_address=service,
        default_satellite="s1",
        links=(
            AccessLink("s1", "access1", "172.31.0.0/24", "172.31.0.2", "172.31.0.254"),
            AccessLink("s2", "access2", "172.31.1.0/24", "172.31.1.2", "172.31.1.254"),
        ),
    )
    backbone = BackboneConfig(network="backbone", prefix="10.2.0.0/24",
                              gs_address="10.2.0.254",
                              satellite_addresses={"s1": "10.2.0.11", "s2": "10.2.0.12"})
    ground = GroundConfig(network="ground1", prefix="10.9.0.0/24",
                          gs_address="10.9.0.254", router_address="10.9.0.253",
                          server_network="ground2", server_prefix="10.10.0.0/24",
                          server_gateway="10.10.0.254", server_name="server",
                          server_address="10.10.0.10", server_port=23)
    return Scenario(ut=ut, backbone=backbone, ground=ground,
                    stable_ground_link=True, nat_source=nat_source)


def test_the_zone_anchor_is_stable_by_default():
    scenario = make_scenario(nat_source=None)
    assert scenario.stable_ground_link is True
    assert scenario.anchor == scenario.ground.gs_id == "gs1"


def test_the_anchor_carries_nat_ownership_into_the_gs_config():
    scenario = make_scenario()
    configs = build_configs(scenario, plan_labels(scenario.ut.satellites), key="k" * 64)
    gs = configs["gs"]
    assert gs["stable_ground_link"] is True
    assert gs["anchor"] == {"gs_id": "gs1", "ground_address": "10.9.0.254",
                            "nat_source": NAT}


def test_the_gs_masquerades_the_service_prefix_on_the_ground_iface():
    commands = snat_commands(make_scenario())
    assert len(commands) == 1
    command = commands[0]
    assert "iptables -t nat" in command
    assert "POSTROUTING" in command
    assert "-s " + NAT in command
    assert "-o ground1" in command
    assert command.rstrip().endswith("MASQUERADE")
    # Idempotent: a restart must not stack duplicate rules.
    assert "-C POSTROUTING" in command and "-A POSTROUTING" in command


def test_nat_is_off_unless_the_scenario_asks_for_it():
    assert snat_commands(make_scenario(nat_source=None)) == []


def test_a_service_address_outside_the_nat_prefix_is_rejected():
    with pytest.raises(ValueError, match="outside nat_source"):
        make_scenario(service="10.64.1.10")


def test_the_ground_router_learns_no_route_to_a_translated_service_address():
    node = RecordingNode()
    _configure_ground_router(node, make_scenario())
    script = node.files["/etc/ut/gr.sh"]
    assert SERVICE not in script


def test_without_nat_the_ground_router_still_routes_the_service_address():
    node = RecordingNode()
    _configure_ground_router(node, make_scenario(nat_source=None))
    script = node.files["/etc/ut/gr.sh"]
    assert "ip route replace {}/32 via 10.9.0.254 dev ground1".format(SERVICE) in script
