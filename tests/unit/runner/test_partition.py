from datetime import datetime, timedelta, timezone
from dataclasses import replace

from skyseed.pc.compiler import BackendInstruction, PhysicalOperation, PhysicalPlan
from skyseed.runner.partition import PlanPartition


def test_cross_link_keeps_global_port_and_mac_and_lowers_only_the_local_end():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    a = dict(node_id="a", interface="a1", mac="02:00:00:00:00:01", port=8)
    b = dict(node_id="b", interface="b1", mac="02:00:00:00:00:02", port=9)
    ends = dict(endpoints=[a, b], resource="a-b")
    steps = (
        BackendInstruction("veth.create", None, ends),
        BackendInstruction("interface.configure", "a", dict(mtu=1500)),
        BackendInstruction("interface.configure", "b", dict(mtu=1500)),
        BackendInstruction("link.activate", None, ends),
    )
    active = PhysicalOperation(now, "establish", ("a", "b"), steps)
    unilateral = replace(active, kind="update", instructions=(BackendInstruction("netem.replace", "b", {}),))
    plan = PhysicalPlan(
        now,
        now + timedelta(seconds=1),
        "link",
        "bpf",
        "example",
        dict(nodes=[a, b], links=[dict(link_id=("a", "b"))], destinations=[]),
        (active,),
        (unilateral,),
        (),
    )
    for local, remote in ((a, b), (b, a)):
        vm = PlanPartition([local["node_id"]], {("a", "b"): 17}, "trunk")
        (origin,) = vm.select([plan])
        assert origin.initial_operations == (active,)
        (worker,) = vm.lower([origin])
        create, configure, bind = worker.initial_operations[0].instructions
        assert create.opcode == "trunk.create" and create.parameters["vlan"] == 17
        assert create.parameters["endpoints"] == [local]
        assert configure.node_id == local["node_id"]
        assert bind.opcode == "trunk.activate" and bind.parameters["peer_mac"] == remote["mac"]
        assert bind.parameters["endpoints"][0]["port"] == local["port"]
        assert bool(worker.operations) == (local == b)


def test_leaf_bounds_leave_a_port_for_the_uplink():
    p = PlanPartition([], {}, "ss-vm-trunk")
    assert p.leaf(1) == p.leaf(512)
    assert p.leaf(512) != p.leaf(513)
    assert len({p.leaf(tag) for tag in range(1, 4095)}) == 8
