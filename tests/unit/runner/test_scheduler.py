"""Contract tests for independent late nodes and fixed scheduled times."""
from datetime import datetime, timedelta, timezone
from dataclasses import replace
import json
import time

import pytest

from skyseed.pc.compiler import BackendInstruction, PhysicalOperation, PhysicalPlan
from skyseed.runner import Runner, Deployment
import skyseed.runner.runner as implementation


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


class TestDeployment(Deployment):
    __test__ = False

    def containers(self):
        return {node: {"Config": {"Image": "test", "Labels": {
                    "org.seedsecuritylabs.seedemu.meta.skyseed.scene_id": node}},
                "State": {"Running": True, "Pid": 1}, "NetworkSettings": {"Networks": {}}}
                for node in ("a", "b")}


class SlowNodeChannel:
    def __init__(self, *args):
        self.jobs = {}
        self.generation = 0
        self.active = 0

    def request(self, command, **parameters):
        started = time.monotonic()
        result = None
        if command == "node_slice":
            result = []
            for item in parameters["jobs"]:
                if "node" in item:
                    self.request("prepare_node", **item)
                progress = self.request("step", job=item["job"])["result"]
                progress["completed"] = time.monotonic()
                result.append(progress)
        elif command == "prepare_node":
            self.jobs[parameters["job"]] = [100 if parameters["node"] == "a" else 1, 1]
        elif command == "generation":
            self.generation += 1
            self.jobs[parameters["job"]] = [1, self.generation]
        elif command == "reclaim":
            self.jobs[parameters["job"]] = [1, None]
        elif command == "step":
            job = self.jobs[parameters["job"]]
            time.sleep(.002)
            job[0] -= 1
            result = {"done": job[0] == 0, "value": job[1]}
        elif command == "publish":
            result = {"previous": self.active, "activated": time.monotonic()}
            self.active = parameters["generation"]
        return {"result": result, "started": started, "completed": time.monotonic()}

    def close(self):
        pass


def test_late_table_does_not_block_another_node_or_move_the_origin(monkeypatch, tmp_path):
    monkeypatch.setattr(implementation, "CommandChannel", SlowNodeChannel)
    targets = {"nodes": tuple({"node_id": node, "service": node, "static_addresses": (),
                               "identity_address": f"198.18.0.{index}/32"}
                              for index, node in enumerate(("a", "b"), 1)),
               "destinations": (), "address_pools": ("198.18.0.0/16",)}
    timestamp = START + timedelta(seconds=.02)
    operations = tuple(PhysicalOperation(timestamp, "install", node, (
        BackendInstruction("bpf.rule", node, {}),)) for node in ("a", "b"))
    plan = PhysicalPlan(START, START + timedelta(seconds=.4), "route", "bpf", "one",
                        targets, operations=operations)
    with Runner([plan], TestDeployment(tmp_path), output=tmp_path / "run", program=b"test") as runner:
        runner.run()
    records = [json.loads(line) for line in (tmp_path / "run/execution.jsonl").read_text().splitlines()]
    clock, = [record for record in records if record["kind"] == "clock"]
    adoption = {node: record for record in records if record["kind"] == "route"
                for item in record["adoptions"] for node in item["nodes"]}
    assert adoption["b"]["activated"] < adoption["a"]["activated"]
    assert adoption["b"]["activated"] >= clock["origin"] + .02
    assert adoption["a"]["activated"] >= clock["origin"] + .02
    assert adoption["a"]["adoptions"][0]["scheduled"] == timestamp.isoformat()
    assert records[-1]["completed"] >= clock["origin"] + .4


def inputs(times):
    targets = {"nodes": tuple({"node_id": node, "service": node, "static_addresses": (),
                               "identity_address": f"198.18.0.{index}/32"}
                              for index, node in enumerate(("a", "b"), 1)),
               "destinations": (), "address_pools": ("198.18.0.0/16",)}
    return [PhysicalPlan(START + timedelta(seconds=start), START + timedelta(seconds=end),
                         "route", "bpf", "one", targets, operations=tuple(
                             PhysicalOperation(START + timedelta(seconds=at), "install", node,
                                               (BackendInstruction("bpf.rule", node, {}),))
                             for at, node in operations))
            for start, end, operations in times]


def publications(tmp_path):
    records = [json.loads(line) for line in (tmp_path / "run/execution.jsonl").read_text().splitlines()]
    origin = next(record["origin"] for record in records if record["kind"] == "clock")
    return [(node, record["activated"] - origin) for record in records if record["kind"] == "route"
            for adoption in record["adoptions"] for node in adoption["nodes"]]


@pytest.mark.parametrize("slow", ["apply", "publish"])
def test_independent_calls_overlap_in_both_directions(monkeypatch, tmp_path, slow):
    from threading import Event
    entered, other_ran = Event(), Event()
    observed = []
    class Channel(SlowNodeChannel):
        def request(self, command, **parameters):
            if command in {"apply", "publish"}:
                if command == slow:
                    entered.set()
                    assert other_ran.wait(3), f"{command} blocked the other stream"
                else:
                    assert entered.is_set()
                    other_ran.set()
                observed.append(command)
            return super().request(command, **parameters)

    monkeypatch.setattr(implementation, "CommandChannel", Channel)
    route_time, link_time = (.15, .02) if slow == "apply" else (.02, .15)
    route, = inputs([(0, .3, [(route_time, "b")])])
    edge = PhysicalOperation(START + timedelta(seconds=link_time), "establish", ("a", "b"), ())
    with Runner([route, replace(route, stream="link", operations=(edge,))],
                TestDeployment(tmp_path), output=tmp_path / "run", program=b"test") as runner:
        runner.run()
    assert sorted(observed) == ["apply", "publish"]


def test_three_slow_node_updates_do_not_block_later_independent_work(monkeypatch, tmp_path):
    monkeypatch.setattr(implementation, "CommandChannel", SlowNodeChannel)
    plans = inputs([(0, .01, []), (.01, .02, [(.01, "a")]),
                    (.02, .03, [(.02, "a")]), (.03, .04, [(.03, "a")]),
                    (.04, .1, [(.04, "b")])])
    with Runner(plans, TestDeployment(tmp_path), output=tmp_path / "run", program=b"test") as runner:
        runner.run()
    adopted = publications(tmp_path)
    assert adopted[0][0] == "b"
    assert [node for node, _ in adopted].count("a") == 3


def test_slow_link_backlog_allows_unfinished_table_to_prepare_and_publish(monkeypatch, tmp_path):
    class Channel(SlowNodeChannel):
        def request(self, command, **parameters):
            response = super().request(command, **parameters)
            if command == "apply":
                time.sleep(.008)
                response["completed"] = time.monotonic()
            if command == "prepare_node":
                self.jobs[parameters["job"]][0] = 20
            return response

    monkeypatch.setattr(implementation, "CommandChannel", Channel)
    route, = inputs([(0, .12, [(.02, "a")])])
    edge = PhysicalOperation(START + timedelta(seconds=.005), "update", ("a", "b"), ())
    links = replace(route, stream="link", operations=(edge,) * 40)
    with Runner([route, links], TestDeployment(tmp_path), output=tmp_path / "run", program=b"test") as runner:
        runner.run()
    receipts = [json.loads(line) for line in (tmp_path / "run/execution.jsonl").read_text().splitlines()]
    updates = [r["activated"] for r in receipts if r["kind"] == "link"]
    adoption, = [r["activated"] for r in receipts if r["kind"] == "route"]
    assert len(updates) == 40
    assert updates[0] < adoption < updates[-1]


@pytest.mark.parametrize("fail", [False, True])
def test_netem_batch_preserves_completed_prefix_and_retries_only_unsent_work(monkeypatch, tmp_path, fail):
    applied = []

    class Channel(SlowNodeChannel):
        def request(self, command, **parameters):
            if command == "apply_updates":
                entries = parameters["groups"][:2]
                applied.extend(group[0]["parameters"]["sequence"] for group in entries)
                now = time.monotonic()
                result = {"receipts": [(now, now)] * len(entries)}
                if fail:
                    result["error"] = "netlink rejected next update"
                return {"result": result}
            if command == "apply":
                applied.extend(i["parameters"]["sequence"] for i in parameters["instructions"])
            return super().request(command, **parameters)

    monkeypatch.setattr(implementation, "CommandChannel", Channel)
    template, = inputs([(0, .03, [])])
    operations = tuple(PhysicalOperation(START + timedelta(seconds=.01), "update", ("a", "b"),
                       (BackendInstruction("netem.replace", "a", {"sequence": n}),)) for n in range(9))
    plan = replace(template, stream="link", operations=operations)
    with Runner([plan], TestDeployment(tmp_path), output=tmp_path / "run", program=b"test") as runner:
        if fail:
            with pytest.raises(RuntimeError, match="netlink rejected"):
                runner.run()
        else:
            runner.run()
    assert applied == list(range(2 if fail else 9))
    records = list(map(json.loads, (tmp_path / "run/execution.jsonl").read_text().splitlines()))
    assert len([r for r in records if r["kind"] == "link"]) == len(applied)


def test_received_operations_run_while_later_input_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(implementation, "CommandChannel", SlowNodeChannel)
    plans = inputs([(0, .1, []), (.1, .2, [(.15, "b")]), (.2, .5, [])])
    def source():
        yield plans[0]
        yield plans[1]
        time.sleep(.4)
        yield plans[2]
    with Runner(source(), TestDeployment(tmp_path), output=tmp_path / "run", program=b"test") as runner:
        runner.run()
    adopted = publications(tmp_path)
    assert adopted[0][0] == "b"
    assert .15 <= adopted[0][1] < .3


def test_prepare_restores_delayed_same_start_stream_before_clock(monkeypatch, tmp_path):
    from dataclasses import replace
    calls = []
    class Channel(SlowNodeChannel):
        def request(self, command, **parameters):
            if command == "apply":
                calls.extend(parameters["instructions"])
            return super().request(command, **parameters)
    monkeypatch.setattr(implementation, "CommandChannel", Channel)
    first, second, later = inputs([(0, .1, []), (0, .1, [(0, "b")]), (.1, .2, [(.15, "a")])])
    first = replace(first, stream="link", forwarding_backend="linux")
    second = replace(second, forwarding_backend="linux", initial_operations=second.operations, operations=())
    later = replace(later, forwarding_backend="linux")
    def source():
        yield first
        time.sleep(.05)
        yield second
        yield later
    with Runner(source(), TestDeployment(tmp_path), output=tmp_path / "run") as runner:
        assert runner.origin is None
        assert [item["node_id"] for item in calls] == ["b"]


def test_stop_finishes_current_call_without_waiting_for_future_plan_end(monkeypatch, tmp_path):
    from threading import Timer
    monkeypatch.setattr(implementation, "CommandChannel", SlowNodeChannel)
    plans = inputs([(0, 600, [])])
    with Runner(plans, TestDeployment(tmp_path), output=tmp_path / "run", program=b"test") as runner:
        timer = Timer(.05, runner.stop)
        timer.start()
        runner.run()
        timer.join()
    records = [json.loads(line) for line in (tmp_path / "run/execution.jsonl").read_text().splitlines()]
    assert records[-1]['kind'] == 'stopped'
    assert not any(event['kind'] == 'drained' for event in records)


def test_stop_during_backend_call_does_not_submit_next_due_operation(monkeypatch, tmp_path):
    class StopChannel(SlowNodeChannel):
        calls = 0
        def request(self, command, **parameters):
            response = super().request(command, **parameters)
            if command == 'apply':
                self.calls += 1
                runner.stop()
            return response
    monkeypatch.setattr(implementation, 'CommandChannel', StopChannel)
    targets = {'nodes': (), 'destinations': ()}
    operation = PhysicalOperation(START + timedelta(seconds=.01), 'establish', (), ())
    plan = PhysicalPlan(START, START + timedelta(seconds=600), 'link', 'linux', 'one', targets,
                        operations=(operation, operation))
    with Runner([plan], TestDeployment(tmp_path), output=tmp_path / 'run') as runner:
        runner.run()
        assert runner._channel.calls == 1
    records = [json.loads(line) for line in (tmp_path / 'run/execution.jsonl').read_text().splitlines()]
    assert [record['kind'] for record in records].count('link') == 1
    assert records[-1]['kind'] == 'stopped'


def test_stop_during_publication_does_not_start_background_work(monkeypatch, tmp_path):
    class StopOnPublish(SlowNodeChannel):
        def __init__(self, *args):
            super().__init__(*args)
            self.commands = []
        def request(self, command, **parameters):
            self.commands.append(command)
            response = super().request(command, **parameters)
            if command == 'publish':
                runner.stop()
            return response
    monkeypatch.setattr(implementation, 'CommandChannel', StopOnPublish)
    plans = inputs([(0, .1, [(.01, 'b')]), (.1, 600, [(.1, 'b')])])
    with Runner(plans, TestDeployment(tmp_path), output=tmp_path / 'run', program=b'test') as runner:
        runner.run()
        assert runner._channel.commands[-1] == 'publish'
    records = [json.loads(line) for line in (tmp_path / 'run/execution.jsonl').read_text().splitlines()]
    assert records[-1]['kind'] == 'stopped'


def test_staged_restore_and_waiting_successor_share_one_network(monkeypatch, tmp_path):
    events = []

    class Batches(TestDeployment):
        def ready_batches(self):
            facts = self.containers()
            yield {"a": facts["a"]}
            events.append("second batch")
            yield {"b": facts["b"]}

    class Channel(SlowNodeChannel):
        def request(self, command, **parameters):
            if command == "nodes":
                events.append(tuple(target["node_id"] for target in parameters["targets"]))
            if command == "apply":
                events.extend(item["opcode"] for item in parameters["instructions"])
            return super().request(command, **parameters)

    monkeypatch.setattr(implementation, "CommandChannel", Channel)
    first, second = inputs([(0, .02, []), (.02, .04, [])])
    initial_route = PhysicalOperation(START, "install", "a", (BackendInstruction("initial", "a", {}),))
    edge = PhysicalOperation(START, "establish", ("a", "b"), (BackendInstruction("edge", None, {}),))
    first = replace(first, forwarding_backend="linux", initial_operations=(initial_route,))
    link = replace(first, stream="link", initial_operations=(edge,))
    actual_change = PhysicalOperation(second.start_time, "replace", "a", (BackendInstruction("successor", "a", {}),))
    second = replace(second, forwarding_backend="linux",
                     initial_operations=(replace(initial_route, timestamp=second.start_time),),
                     operations=(actual_change,))
    with Runner([first, link], Batches(tmp_path), output=tmp_path / "run") as runner:
        assert events == [("a",), "initial", "second batch", ("b",), "edge"]
        helper = runner._channel
        runner.run()
        idle = time.monotonic()
        time.sleep(.03)
        runner.run([second])
        assert runner._channel is helper
        assert events == [("a",), "initial", "second batch", ("b",), "edge", "successor"]
    rows = [json.loads(line) for line in (tmp_path / "run/execution.jsonl").read_text().splitlines()]
    clocks = [row for row in rows if row["kind"] == "clock"]
    assert len(clocks) == 2 and clocks[1]["origin"] - idle >= .03
    assert clocks[1]["start_time"] == second.start_time.isoformat()
    assert len([row for row in rows if row["kind"] == "ready"]) == 1
    assert len([row for row in rows if row["kind"] == "drained"]) == 2


def test_replay_restores_boundary_before_next_clock(monkeypatch, tmp_path):
    class Channel(SlowNodeChannel):
        def request(self, command, **parameters):
            if command == "prepare":
                self.generation += 1
                self.jobs[parameters["job"]] = [1, self.generation]
            return super().request(command, **parameters)

    monkeypatch.setattr(implementation, "CommandChannel", Channel)
    first, following = inputs([(0, .02, []), (.02, .1, [(.02, "b"), (.05, "b")])])
    edge = PhysicalOperation(following.start_time, "establish", ("a", "b"), ())
    link = replace(following, stream="link", operations=(edge,))
    with Runner([first], TestDeployment(tmp_path), output=tmp_path / "run", program=b"test") as runner:
        runner.run()
        old_channel = runner._channel
        runner.prepare_replay([link, following])
        time.sleep(.03)
        runner.run()
        assert old_channel is runner._channel
    rows = [json.loads(line) for line in (tmp_path / "run/execution.jsonl").read_text().splitlines()]
    clocks = [i for i, row in enumerate(rows) if row["kind"] == "clock"]
    prepare, = [i for i, row in enumerate(rows) if row["kind"] == "replay_prepare"]
    ready, = [i for i, row in enumerate(rows) if row["kind"] == "replay_ready"]
    assert clocks[0] < prepare < ready < clocks[1]
    assert [r["kind"] for r in rows[prepare:ready] if r["kind"] in {"link", "route"}] == ["link", "route"]
    assert rows[clocks[1]]["origin"] - rows[ready]["completed"] >= .03
    later, = [r for r in rows[clocks[1]:] if r["kind"] == "route"]
    assert later["adoptions"][0]["scheduled"] == following.operations[-1].timestamp.isoformat()
