"""Handover commands are the contract between planning and the running network.

These tests pin the exact strings, because a silent change here would move the
UT's traffic to the wrong satellite without any error at runtime.
"""

from __future__ import annotations

import pytest

from skyseed.ut.config import AccessLink, BackboneConfig, GroundConfig, Scenario, UTConfig
from skyseed.ut.handover import describe, gs_commands, handover_commands, ut_commands
from skyseed.ut.mpls import LabelPool, plan_labels


@pytest.fixture
def scenario() -> Scenario:
    ut = UTConfig(
        node_id="ut1",
        service_address="10.64.1.10",
        default_satellite="s1",
        links=(
            AccessLink("s1", "access1", "172.31.0.0/24", "172.31.0.2", "172.31.0.254"),
            AccessLink("s2", "access2", "172.31.1.0/24", "172.31.1.2", "172.31.1.254"),
            AccessLink("s3", "access3", "172.31.2.0/24", "172.31.2.2", "172.31.2.254"),
        ),
    )
    backbone = BackboneConfig(
        network="backbone",
        prefix="10.2.0.0/24",
        gs_address="10.2.0.254",
        satellite_addresses={"s1": "10.2.0.11", "s2": "10.2.0.12", "s3": "10.2.0.13"},
    )
    ground = GroundConfig(
        network="ground1",
        prefix="10.9.0.0/24",
        gs_address="10.9.0.254",
        router_address="10.9.0.253",
        server_network="ground2",
        server_prefix="10.10.0.0/24",
        server_gateway="10.10.0.254",
        server_name="server",
        server_address="10.10.0.10",
    )
    return Scenario(ut=ut, backbone=backbone, ground=ground)


@pytest.fixture
def labels(scenario: Scenario):
    return plan_labels(scenario.ut.satellites)


# ---------------------------------------------------------------------------
# The two commands: exact interface, next hop and label
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "satellite,gateway,device",
    [("s1", "172.31.0.254", "access1"),
     ("s2", "172.31.1.254", "access2"),
     ("s3", "172.31.2.254", "access3")],
)
def test_ut_command_points_default_route_at_the_target_link(scenario, satellite, gateway, device):
    assert ut_commands(scenario, satellite) == [
        "ip route replace default via {} dev {} src 10.64.1.10".format(gateway, device),
    ]


@pytest.mark.parametrize(
    "satellite,label,next_hop",
    [("s1", 1000, "10.2.0.11"),
     ("s2", 1001, "10.2.0.12"),
     ("s3", 1002, "10.2.0.13")],
)
def test_gs_command_uses_that_satellite_label_and_backbone_address(
        scenario, labels, satellite, label, next_hop):
    assert gs_commands(scenario, labels, satellite) == [
        "ip route replace 10.64.1.10/32 encap mpls {} via {} dev backbone".format(
            label, next_hop),
    ]


def test_handover_returns_both_nodes(scenario, labels):
    commands = handover_commands(scenario, labels, "s2")
    assert set(commands) == {"ut", "gs"}
    assert len(commands["ut"]) == 1
    assert len(commands["gs"]) == 1


# ---------------------------------------------------------------------------
# Invariants: what a handover must never change
# ---------------------------------------------------------------------------

def test_service_address_is_identical_in_every_handover(scenario, labels):
    rendered = []
    for satellite in scenario.ut.satellites:
        rendered.extend(ut_commands(scenario, satellite))
        rendered.extend(gs_commands(scenario, labels, satellite))
    # The address appears once per command, always spelled the same way.
    assert all("10.64.1.10" in line for line in rendered)


def test_ground_anchor_and_ground_side_are_absent_from_handover(scenario, labels):
    rendered = " ".join(
        ut_commands(scenario, "s2") + gs_commands(scenario, labels, "s2"))
    # A handover touches the access side and the label only.  The ground anchor,
    # the serving router and the server must not appear at all -- if they did,
    # a switch would disturb the NAT/session path on the ground side.
    assert scenario.ground.gs_address not in rendered   # 10.9.0.254
    assert scenario.ground.router_address not in rendered
    assert scenario.ground.server_address not in rendered


def test_every_satellite_gets_a_distinct_downlink_label(labels):
    values = list(labels.download.values())
    assert len(values) == len(set(values))
    assert all(value >= 1000 for value in values)


def test_uplink_label_is_outside_the_downlink_range(scenario, labels):
    assert labels.upload > max(labels.download.values())


# ---------------------------------------------------------------------------
# Label pool behaviour
# ---------------------------------------------------------------------------

def test_label_pool_is_stable_and_unique():
    pool = LabelPool()
    first = pool.allocate("a")
    assert pool.allocate("a") == first          # same key, same label
    second = pool.allocate("b")
    assert second == first + 1
    assert pool.allocated == {"a": first, "b": second}


def test_label_pool_refuses_reserved_range():
    with pytest.raises(ValueError):
        LabelPool(start=10)


def test_scenario_rejects_unknown_satellite():
    ut = UTConfig(
        node_id="ut1",
        service_address="10.64.1.10",
        default_satellite="s1",
        links=(AccessLink("s1", "access1", "172.31.0.0/24", "172.31.0.2", "172.31.0.254"),),
    )
    backbone = BackboneConfig(
        network="backbone",
        prefix="10.2.0.0/24",
        gs_address="10.2.0.254",
        satellite_addresses={"s2": "10.2.0.12"},
    )
    ground = GroundConfig(
        network="g1", prefix="10.9.0.0/24", gs_address="10.9.0.254",
        router_address="10.9.0.253", server_network="g2", server_prefix="10.10.0.0/24",
        server_gateway="10.10.0.254", server_name="server", server_address="10.10.0.10",
    )
    with pytest.raises(ValueError):
        Scenario(ut=ut, backbone=backbone, ground=ground)


def test_describe_mentions_both_changes(scenario, labels):
    text = describe(scenario, labels, "s2")
    assert "172.31.1.254" in text and "1001" in text
