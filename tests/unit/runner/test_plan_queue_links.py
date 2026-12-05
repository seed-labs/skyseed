"""Link establishment must survive the queue, because it creates the veth pair.

The deployments in this repository run on real veth pairs: a node reaches the
emulated network only after ``veth.create`` has run inside it.  Those
instructions arrive on the ``link`` stream, so a gap between the compiler and
the queue does not show up as an error - it shows up as containers with no
interfaces at all, which then looks like a routing problem.

``PlanQueue.pop`` therefore has to keep link operations in ``group.links`` exactly
as ``Runner._execute_links`` reads them.  ``PhysicalPlan.targets["links"]`` looks
similar but is a deployment registry of plain dicts: extending one into the other
would replace executable operations with data the runner cannot apply.
"""

from datetime import datetime, timedelta, timezone

import pytest
import yaml

from skyseed.pc.link import ConnectionCandidate, LinkConfiguration, LinkProperties, LinkPlan, LinkOperation
from skyseed.pc.network import RoutePlan, RouteOperation, RouteDestination, LogicalExit, ForwardingRule
from skyseed.pc.physical import LinkCandidate
from skyseed.pc.compiler import PlanCompiler, PhysicalOperation
from skyseed.runner.plan_queue import PlanQueue


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def deployment(tmp_path):
    """A minimal deployment directory: the compiler only needs the services."""
    prefix = "org.seedsecuritylabs.seedemu.meta.skyseed."
    services = {node: {"labels": {prefix + "scene_id": node, prefix + "scene_kind": "satellite"},
                       "network_mode": "none"} for node in ("a", "b", "c")}
    path = tmp_path / "deployment"
    path.mkdir()
    (path / "docker-compose.yml").write_text(yaml.safe_dump({"services": services}))
    return path


def at(second):
    return START + timedelta(seconds=second)


def connection():
    reports = {"a": LinkCandidate("a", "b", propagation_delay_s=0.004)}
    return LinkConfiguration(ConnectionCandidate(("a", "b"), reports),
                             LinkProperties(("a", "b"), 1_000_000, 0.004, 25))


def route():
    return ForwardingRule(RouteDestination("endpoint", "zone"), "push",
                          LogicalExit(("a", "b"), "a"), None, 30)


def scheduled(deployment):
    value = connection()
    links = [LinkPlan(at(0), at(5), {}, (LinkOperation(at(1), "establish", value.id, value),))]
    routes = [RoutePlan(at(0), at(12), {}, (RouteOperation(at(2), "a", "install", route()),))]
    queue = PlanQueue()
    for plan in PlanCompiler(deployment).compile_plans(link_plans=iter(links),
                                                       route_plans=iter(routes)):
        queue.accept(plan)
    queue.finish()
    groups = []
    while queue.timestamp is not None:
        groups.append(queue.pop())
    return groups


def test_the_establish_operation_reaches_the_queue_as_a_veth_operation(deployment):
    groups = scheduled(deployment)
    operations = [operation for group in groups for operation in group.links]
    assert operations, "the link stream was dropped before it reached the Runner"
    opcodes = [item.opcode for operation in operations for item in operation.instructions]
    assert "veth.create" in opcodes
    # The Runner looks up operation.target, so these must be operations.
    assert all(isinstance(operation, PhysicalOperation) for operation in operations)


def test_link_targets_are_a_registry_not_executable_operations(deployment):
    value = connection()
    plans = list(PlanCompiler(deployment).compile_plans(
        link_plans=[LinkPlan(at(0), at(5), {}, (LinkOperation(at(1), "establish", value.id, value),))],
        route_plans=[]))
    targets = plans[0].targets["links"]
    assert targets and all(isinstance(target, dict) for target in targets)

    operations = [operation for group in scheduled(deployment) for operation in group.links]
    assert operations and all(isinstance(operation, PhysicalOperation) for operation in operations)
    assert not any(isinstance(operation, dict) for operation in operations)
