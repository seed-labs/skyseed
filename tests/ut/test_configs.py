"""Generated agent configs: one key, checked labels, no absolute instants."""

from __future__ import annotations

import json

import pytest

from skyseed.ut.config import AccessLink, BackboneConfig, GroundConfig, Scenario, UTConfig
from skyseed.ut.configs import build_configs, label_index, new_key
from skyseed.ut.mpls import plan_labels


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
        network="backbone", prefix="10.2.0.0/24", gs_address="10.2.0.254",
        satellite_addresses={"s1": "10.2.0.11", "s2": "10.2.0.12", "s3": "10.2.0.13"},
    )
    ground = GroundConfig(
        network="ground1", prefix="10.9.0.0/24", gs_address="10.9.0.254",
        router_address="10.9.0.253", server_network="ground2", server_prefix="10.10.0.0/24",
        server_gateway="10.10.0.254", server_name="server", server_address="10.10.0.10",
    )
    return Scenario(ut=ut, backbone=backbone, ground=ground)


@pytest.fixture
def configs(scenario):
    return build_configs(scenario, plan_labels(scenario.ut.satellites))


def test_all_three_share_exactly_one_key(configs):
    key = configs["key"]
    assert configs["ut"]["key"] == key
    assert configs["gs"]["key"] == key
    for satellite in configs["satellites"].values():
        assert satellite["key"] == key
    assert len(key) == 64


def test_key_is_generated_per_build(scenario):
    plan = plan_labels(scenario.ut.satellites)
    first = build_configs(scenario, plan)["key"]
    second = build_configs(scenario, plan)["key"]
    assert first != second
    assert build_configs(scenario, plan, key="fixed")["key"] == "fixed"


def test_labels_are_indexed_by_ut_satellite_and_direction(configs):
    labels = configs["labels"]
    assert labels["ut1 s1 down"] == 1000
    assert labels["ut1 s2 down"] == 1001
    assert labels["ut1 s3 down"] == 1002
    # One uplink FEC shared by every satellite.
    assert labels["ut1 s1 up"] == labels["ut1 s2 up"] == labels["ut1 s3 up"]


def test_duplicate_downlink_labels_are_rejected(scenario):
    with pytest.raises(ValueError):
        label_index("ut1", type("Plan", (), {"download": {"s1": 1000, "s2": 1000},
                                             "upload": 2000})())


def test_uplink_colliding_with_a_downlink_is_rejected():
    with pytest.raises(ValueError):
        label_index("ut1", type("Plan", (), {"download": {"s1": 1000}, "upload": 1000})())


def test_configs_carry_no_absolute_instant(configs):
    text = json.dumps(configs)
    for forbidden in ("activate_at", "activateAt", "switch_at"):
        assert forbidden not in text
    # ...but the relative values that the GS uses to compute T are present.
    assert configs["gs"]["handover_lead"] > 0
    assert configs["gs"]["decision_margin"] > 0
    assert configs["gs"]["grace_seconds"] > 0


def test_control_addresses_are_explicit(configs):
    assert configs["ut"]["control_address"] == "10.64.1.10"
    assert configs["gs"]["control_address"] == "10.2.0.254"
    for name, satellite in configs["satellites"].items():
        assert satellite["control_address"] == "10.2.0.{}".format(
            {"s1": "11", "s2": "12", "s3": "13"}[name])


def test_corrupt_key_drifts_exactly_one_satellite(scenario):
    """Fault injection: the GS signs normally, one satellite cannot verify."""
    plan = plan_labels(scenario.ut.satellites)
    configs = build_configs(scenario, plan, key="a" * 63 + "f", corrupt_key_for=("s2",))

    broken = configs["satellites"]["s2"]["key"]
    assert broken != configs["key"]
    assert broken[:-1] == configs["key"][:-1]        # one-character drift
    assert configs["satellites"]["s1"]["key"] == configs["key"]
    assert configs["gs"]["key"] == configs["key"]


def test_satellite_only_lists_its_own_access_networks(configs):
    assert set(configs["satellites"]["s1"]["access"]) == {"access1"}
    assert set(configs["satellites"]["s2"]["access"]) == {"access2"}
