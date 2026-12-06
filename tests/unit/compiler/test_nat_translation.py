"""Centralised NAT is part of the plan, not a script beside it.

The translation point has to exist before any business prefix is published, so
it is compiled into the first physical batch and named in ``targets`` where the
control plane (and the map) can see it.
"""

from datetime import datetime, timedelta, timezone

import pytest
import yaml

from skyseed.pc.link import ConnectionCandidate, LinkConfiguration, LinkProperties, LinkPlan, LinkOperation
from skyseed.pc.physical import LinkCandidate
from skyseed.pc.compiler import PlanCompiler


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def deployment(tmp_path):
    prefix = "org.seedsecuritylabs.seedemu.meta.skyseed."
    services = {node: {"labels": {prefix + "scene_id": node, prefix + "scene_kind": "router"},
                       "network_mode": "none"} for node in ("a", "b", "c")}
    path = tmp_path / "deployment"
    path.mkdir()
    (path / "docker-compose.yml").write_text(yaml.safe_dump({"services": services}))
    return path


def link_plan(offset, satellite):
    value = LinkConfiguration(
        ConnectionCandidate(("a", "b"), {"a": LinkCandidate("a", "b", propagation_delay_s=0.004)}),
        LinkProperties(("a", "b"), 1_000_000, 0.004, 25))
    return LinkPlan(START + timedelta(seconds=offset), START + timedelta(seconds=offset + 5),
                    {}, (LinkOperation(START + timedelta(seconds=offset + 1), "establish", value.id, value),))


NAT = {"node": "a", "source": "192.0.2.0/24", "egress": "ground1", "backend": "legacy"}


def test_the_nat_point_is_named_in_the_plan_targets(deployment):
    plans = list(PlanCompiler(deployment, forwarding_backend="linux", nat_translations=(NAT,))
                 .compile_plans(link_plans=[link_plan(0, "s1")]))
    assert plans[0].targets["nat"] == (NAT,)


def test_the_nat_instruction_is_emitted_once_in_the_first_batch(deployment):
    plans = list(PlanCompiler(deployment, forwarding_backend="linux", nat_translations=(NAT,))
                 .compile_plans(link_plans=[link_plan(0, "s1"), link_plan(10, "s2")]))
    assert len(plans) == 2

    first = [item for operation in plans[0].initial_operations
             for item in operation.instructions if item.opcode == "nat.masquerade"]
    assert len(first) == 1
    assert first[0].node_id == "a"
    assert first[0].parameters["source"] == "192.0.2.0/24"
    assert first[0].parameters["backend"] == "legacy"

    later = [item for plan in plans[1:] for operation in plan.initial_operations
             for item in operation.instructions if item.opcode == "nat.masquerade"]
    assert later == [], "the translation point is initial state, not a per-batch operation"


def test_a_plan_without_nat_carries_no_nat_target(deployment):
    plans = list(PlanCompiler(deployment, forwarding_backend="linux")
                 .compile_plans(link_plans=[link_plan(0, "s1")]))
    assert "nat" not in plans[0].targets


def test_the_nat_node_is_added_to_the_plan_nodes(deployment):
    plans = list(PlanCompiler(deployment, forwarding_backend="linux", nat_translations=(NAT,))
                 .compile_plans(link_plans=[link_plan(0, "s1")]))
    identities = {node["node_id"] for node in plans[0].targets["nodes"]}
    assert "a" in identities
