"""Apply prepared PhysicalPlans on one monotonic clock."""
from collections import deque
from bisect import insort
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from pathlib import Path
from queue import Queue, Empty
from threading import Thread
import time

from ..pc.compiler.bpf.compile_program import compile_label_program
from ..pc.handover import validate_handovers
from ..pc.plan_file import load_plans
from .deployment import Deployment
from .execution_process import CommandChannel
from .handover_schedule import HandoverSchedule
from .plan_queue import PlanQueue, gated_instructions, handover_batches, instruction_record


class _Journal:
    """Observation IO cannot occupy the scheduled execution channel."""
    def __init__(self, path, store):
        self.path, self.store = path, store
        self.queue = Queue()
        self.error = None
        self.stream = self.path.open("x")
        self.thread = Thread(target=self._write, name="skyseed-observation")
        self.thread.start()

    def append(self, record):
        self.queue.put(record)

    def _write(self):
        try:
            with self.stream as output:
                sequence = 0
                store = self.store
                stopping = False
                while True:
                    record = self.queue.get()
                    if record is None:
                        break
                    batch = [record]
                    while len(batch) < 64:
                        try:
                            record = self.queue.get_nowait()
                        except Empty:
                            break
                        if record is None:
                            stopping = True
                            break
                        batch.append(record)
                    values = {}
                    for record in batch:
                        output.write(json.dumps(record, separators=(",", ":")) + "\n")
                        values[f"runner/events/{sequence:09d}"] = record
                        sequence += 1
                    output.flush()
                    if store is not None:
                        try:
                            store.put_many(values)
                        except BaseException as error:
                            self.error = error
                            store = None  # Preserve the accepted file records even if etcd fails.
                    if stopping:
                        break
        except BaseException as error:
            self.error = error

    def close(self):
        self.queue.put(None)
        self.thread.join()
        if self.error is not None:
            raise self.error


class Runner:
    """Prepare, run once on a monotonic clock, and explicitly release resources.

    Deployment lifecycle stays with the caller. run() drains the accepted plan
    interval and leaves the last network state in place until close(). stop()
    ends scheduling early after the current call, retaining actual receipts.
    """
    def __init__(self, plans, deployment, *, output, store=None, program=None,
                 handover_plans=None, handover_key=None, alternate_plans=None):
        self.deployment = deployment if isinstance(deployment, Deployment) else Deployment(deployment)
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        self.store, self.program = store, program
        self._handover_plans = handover_plans
        self._handover_key = handover_key
        self._handover = None
        self._handover_activations = {}
        self._handover_decisions = {}
        self._plans = iter(plans)
        self._alternate_source = alternate_plans
        self._alt_plans = None
        self._alt_queue = PlanQueue()
        self._alt_plan = None
        self._alt_done = False
        self._switch_time = None
        self._channel = self._journal = self._loader = self._next = None
        self._pending = []
        self._plan_queue = PlanQueue()
        self._maintenance = deque()
        self._node_jobs = deque()
        self._busy_nodes = set()
        self._publication = None
        self._nodes = {}
        self._prefixes = set()
        self._serial = 0
        self.origin = self.start_time = self.backend = None
        self._prepared = self._ran = self._exhausted = False
        self._stop_requested = False

    def _record(self, kind, **fields):
        self._journal.append({"kind": kind, **fields})

    def _read(self):
        return next(self._plans, None)

    def _receive(self, horizon):
        """Decode ahead independently; an unavailable successor blocks no known work."""
        if self._switch_time is None and self._next is not None and self._next.done():
            plan = self._next.result()
            if plan is None:
                self._plan_queue.finish()
                self._exhausted = True
                self._next = None
            elif plan.start_time <= horizon:
                self._plan_queue.accept(plan)
                self._next = self._loader.submit(self._read)
        while self._plan_queue.timestamp is not None and self._plan_queue.timestamp <= horizon:
            self._enqueue(self._plan_queue.pop())
        if self._switch_time is not None:
            self._receive_alternate(horizon)

    def _receive_alternate(self, horizon):
        """Feed the alternate branch from the switch point onwards.

        The alternate file is read from its start so each stream's initial
        state handling stays intact; groups before the switch instant are
        discarded because that part of the timeline already ran.
        """
        if self._alt_plans is None:
            return
        while not self._alt_done:
            if self._alt_plan is None:
                try:
                    self._alt_plan = next(self._alt_plans)
                except StopIteration:
                    self._alt_done = True
                    self._alt_queue.finish()
                    break
            if self._alt_plan.start_time > horizon:
                break
            self._alt_queue.accept(self._alt_plan)
            self._alt_plan = None
        while (self._alt_queue.timestamp is not None
               and self._alt_queue.timestamp < self._switch_time):
            self._alt_queue.pop()
        while (self._alt_queue.timestamp is not None
               and self._alt_queue.timestamp <= horizon):
            self._enqueue(self._alt_queue.pop())
        if self._alt_done and not self._alt_queue.pending:
            self._exhausted = True

    def _schedule_switch(self, switch_time):
        """Move future batches onto the alternate branch after a rejection."""
        if self._alt_plans is None or self._switch_time is not None:
            return
        self._switch_time = switch_time
        kept, dropped = [], []
        for entry in self._plan_queue.pending:
            (kept if entry[0] < switch_time else dropped).append(entry)
        self._plan_queue.pending = kept
        # Prepared-but-unpublished states from the old branch must go too.
        self._pending = [state for state in self._pending
                         if state["group"].timestamp < switch_time]
        if self._publication is not None:
            selected = self._publication.get("selected") or []
            if any(state["group"].timestamp >= switch_time for state, _ in selected):
                self._publication = None
        self._record("track_switch", source="alternate",
                     switch_time=switch_time.isoformat(), dropped_batches=len(dropped))

    def _known_through(self, timestamp):
        if self._exhausted or self._plan_queue.previous_start >= timestamp:
            return True
        if self._next is not None and self._next.done():
            plan = self._next.result()
            return plan is None or plan.start_time >= timestamp
        return False

    def _enqueue(self, group):
        self._serial += 1
        by_node, marks = {}, {}
        for operation in group.routes:
            node = operation.target
            base = len(by_node.get(node, ()))
            flagged = []
            for offset, instruction in enumerate(operation.instructions):
                if instruction.source_handover:
                    flagged.append((base + offset, instruction.source_handover))
            by_node.setdefault(node, []).extend(
                instruction_record(item) for item in operation.instructions)
            if flagged:
                marks.setdefault(node, []).extend(flagged)
        state = {
            "group": group,
            "id": self._serial,
            "ready": False,
            "links_done": False,
            "remaining": set(by_node),
            "instructions": by_node,
            "handover_marks": marks,
            "handover_gated": {},
            "published_counts": {},
            "versions": {},
            "started_nodes": set(),
            "link_remaining": [
                (operation, [instruction_record(item) for item in operation.instructions])
                for operation in group.links
            ],
        }
        state["work"] = self._prepare_resources(state)
        insort(self._pending, state, key=lambda item: (item["group"].timestamp, item["id"]))

    def _prepare_resources(self, state):
        group = state["group"]
        new_node = False
        for identity, target in group.targets.items():
            if identity in self._nodes:
                if self._nodes[identity] != target:
                    raise ValueError(f"changed physical node target {identity}")
                continue
            container = self._containers[target["service"]]
            labels = container["Config"]["Labels"]
            actual = labels.get("org.seedsecuritylabs.seedemu.meta.skyseed.scene_id")
            if actual != identity or not container["State"]["Running"]:
                raise ValueError(f"deployment does not match planned node {identity}")
            expected = {address for _, address in target["static_addresses"]}
            actual_addresses = {item["IPAddress"] for item in container["NetworkSettings"]["Networks"].values()}
            if not expected <= actual_addresses:
                raise ValueError(f"deployment static addresses differ at {identity}")
            self._channel.request("nodes", targets=[{**target, "pid": container["State"]["Pid"]}])
            self._nodes[identity] = target
            new_node = True
            yield
        changed = not group.prefixes <= self._prefixes
        self._prefixes.update(group.prefixes)
        if self.backend == "bpf" and (new_node or changed):
            self._channel.request("prefixes", prefixes=sorted(self._prefixes))
            yield
        state["ready"] = True
        self._record("available", scheduled=group.timestamp.isoformat(), completed=time.monotonic(),
                     nodes=len(group.targets), link_operations=len(group.links), route_operations=len(group.routes))
        yield

    def _load_handover_plans(self):
        """Verify and schedule the handover stream; no data-plane work here.

        Signatures are checked at load, and overlapping intents for one UT are
        rejected individually: the earlier intent stays accepted so one bad
        record cannot discard the batch.
        """
        source = self._handover_plans
        if source is None:
            return
        path = Path(source)
        if not path.exists():
            return
        records = list(handover_batches(load_plans(path)))
        accepted, rejected = validate_handovers(records, self._handover_key)
        self._handover = HandoverSchedule(accepted, reader=self._read_adoption)
        self._handover_activations = {}
        for plan in accepted:
            self._handover_activations.setdefault(plan.activate_at, {})[plan.handover_id] = plan.attempt
        self._record("handover_plan_loaded", path=str(path), count=len(records),
                     accepted=len(accepted),
                     rejected=[{"handover_id": plan.handover_id, "attempt": plan.attempt,
                                "reason": reason} for plan, reason in rejected])

    def _read_adoption(self, plan):
        """Read one adoption result from the Store; absent means "not yet"."""
        if self.store is None:
            return None
        try:
            return self.store.get(f"adoption/{plan.handover_id}/{plan.attempt}")
        except OSError:
            return None

    def _advance_handover(self, now):
        """Emit trigger/adoption events due at the current monotonic instant."""
        schedule = self._handover
        if not schedule:
            return
        plan_now = self.start_time + timedelta(seconds=now - self.origin)
        for event in schedule.advance(plan_now):
            fields = {"handover_id": event.handover_id, "attempt": event.attempt,
                      "target_sat": event.target_sat}
            if event.status is not None:
                fields["status"] = event.status
            if event.reason is not None:
                fields["reason"] = event.reason
            if event.kind == "handover_adoption":
                self._handover_decisions[(event.handover_id, event.attempt)] = event.status
                fields["decision"] = event.status
            self._record(event.kind, **fields)
            if event.kind == "handover_adoption" and event.status != "adopted":
                # Batches compiled after this instant assume the switch never
                # happened; the alternate branch was compiled that way.
                # Switch at the activation instant: the decision is known
                # ~2 s earlier, and taking the alternate batch for that instant
                # keeps the two branches from disagreeing about churn.
                self._schedule_switch(plan_now)

    def _handover_decision(self, timestamp):
        """Outcome of every intent activating at this batch, keyed by handover.

        Values stay None until the decision exists.  Marked tables are prepared
        only once every value is known, so a rejected intent removes its
        instructions before any table is built.
        """
        keys = self._handover_activations.get(timestamp)
        if not keys:
            return None
        return {handover_id: self._handover_decisions.get((handover_id, attempt))
                for handover_id, attempt in keys.items()}

    def prepare(self):
        if self._prepared:
            raise RuntimeError("Runner has already been prepared")
        first = next(self._plans)
        if first.forwarding_backend not in {"bpf", "linux"}:
            raise ValueError(f"unsupported Runner backend {first.forwarding_backend}")
        self.backend = first.forwarding_backend
        self._plan_queue.accept(first)
        self.start_time = first.start_time
        self._journal = _Journal(self.output / "execution.jsonl", self.store)
        self._load_handover_plans()
        if self._alternate_source is not None:
            self._alt_plans = iter(load_plans(Path(self._alternate_source)))
        begun = time.monotonic()
        try:
            self._loader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skyseed-plan-reader")
            self._next = self._loader.submit(self._read)
            # Before starting the clock, establish the complete initial group.
            # Only this preparation boundary waits for the next batch start.
            while True:
                following = self._next.result()
                if following is None or following.start_time > self.start_time:
                    break
                self._plan_queue.accept(following)
                self._next = self._loader.submit(self._read)
            self._containers = self.deployment.containers()
            image = next(iter(self._containers.values()))["Config"]["Image"]
            program = self.program
            if self.backend == "bpf" and program is None:
                program = compile_label_program()
            self._channel = CommandChannel(image, self.backend, program, self.output / "helper.log")
            self._enqueue(self._plan_queue.pop())
            self._restore_initial(self._pending.pop(0))
            self._prepared = True
            self._record("ready", started=begun, completed=time.monotonic(), start_time=self.start_time.isoformat())
        except BaseException as error:
            try:
                self.close()
            except BaseException as cleanup:
                error.add_note(f"cleanup also failed: {cleanup}")
            raise
        return self

    def _restore_initial(self, state):
        for _ in state["work"]:
            pass
        self._execute_links(state)
        if self.backend == "bpf" and state["remaining"]:
            instructions = [item for values in state["instructions"].values() for item in values]
            self._channel.request("prepare", job="initial", instructions=instructions)
            while True:
                result = self._channel.request("step", job="initial")["result"]
                if result["done"]:
                    break
            self._publish(result["value"], [(state, set(state["remaining"]))])
        elif self.backend == "linux":
            self._execute_linux(state)


    def _execute_links(self, state):
        waiting = []
        for operation, instructions in state["link_remaining"]:
            if self._stop_requested:
                return
            # Link operations target an endpoint pair; the plan's initial
            # NAT/state operations target one node and are strings.
            targets = (operation.target,) if isinstance(operation.target, str) else operation.target
            if not all(node in self._nodes for node in targets):
                waiting.append((operation, instructions))
                continue
            response = self._channel.request("apply", instructions=instructions)
            self._record("link", scheduled=operation.timestamp.isoformat(), target=operation.target,
                         operation=operation.kind, started=response["started"],
                         activated=response["completed"], completed=response["completed"])
        state["link_remaining"] = waiting
        state["links_done"] = not waiting

    def _execute_linux(self, state):
        for operation in state["group"].routes:
            if self._stop_requested:
                return
            response = self._channel.request("apply", instructions=[
                instruction_record(item) for item in operation.instructions])
            self._record("route", scheduled=operation.timestamp.isoformat(), target=operation.target,
                         operation=operation.kind, started=response["started"],
                         activated=response["completed"], completed=response["completed"])
        state["remaining"].clear()

    def _prepare_node(self, state, node):
        job = f"table-{state['id']}-{node}"
        marked = state["handover_marks"].get(node, ())
        outcome = self._handover_decision(state["group"].timestamp) if marked else None
        instructions, withheld = gated_instructions(state["instructions"][node], marked, outcome)
        if marked:
            state["handover_gated"][node] = list(withheld)
            attempts = self._handover_activations.get(state["group"].timestamp) or {}
            dropped_by_handover = {}
            for index, handover in marked:
                if index in withheld:
                    label = "%s#%s" % (handover, attempts.get(handover))
                    dropped_by_handover[label] = dropped_by_handover.get(label, 0) + 1
            self._record("handover_gate", scheduled=state["group"].timestamp.isoformat(),
                         node=node, decisions=outcome, marked=len(marked),
                         dropped=len(withheld), by_handover=dropped_by_handover,
                         remaining=len(instructions))
        self._channel.request("prepare_node", job=job, node=node, instructions=instructions)
        yield
        while True:
            result = self._channel.request("step", job=job)["result"]
            if result["done"]:
                state["versions"][node] = result["value"]
                state["published_counts"][node] = len(instructions)
                self._record("prepared", scheduled=state["group"].timestamp.isoformat(),
                             node=node, version=result["value"], completed=time.monotonic())
                self._busy_nodes.remove(node)
                return
            yield

    def _start_node_jobs(self):
        earlier = set()
        prepared = {}
        for state in self._pending:
            decisions = self._handover_decision(state["group"].timestamp)
            if (state["handover_marks"] and decisions is not None
                    and any(status is None for status in decisions.values())):
                # A marked table must be prepared exactly once: the helper applies
                # instructions to retained node state, so preparing a full table
                # first would overwrite the rule a rejection has to keep.
                earlier.update(state["remaining"])
                continue
            for node in state["remaining"]:
                if (state["ready"] and node not in earlier and node not in self._busy_nodes
                        and node not in state["started_nodes"] and prepared.get(node, 0) < 2):
                    self._busy_nodes.add(node)
                    state["started_nodes"].add(node)
                    self._node_jobs.append(self._prepare_node(state, node))
                if node in state["started_nodes"]:
                    prepared[node] = prepared.get(node, 0) + 1
                if node not in state["versions"]:
                    earlier.add(node)

    def _choose_publication(self, now):
        if self._publication is not None:
            return
        selected, blocked = [], set()
        for state in self._pending:
            remaining = state["remaining"]
            if not remaining:
                continue
            ready = remaining.intersection(state["versions"]) - blocked
            due = self._due(state)
            if due > now:
                # Prepare the next complete publication early. A late predecessor
                # is not hidden by a future generation.
                if (not blocked and not selected and ready == remaining
                        and self._known_through(state["group"].timestamp)):
                    selected.append((state, ready))
                break
            if ready:
                selected.append((state, ready))
            blocked.update(remaining)
        if selected:
            publication = {"selected": selected, "ready": False,
                           "due": max(self._due(state) for state, _ in selected)}
            publication["work"] = self._prepare_publication(publication)
            self._publication = publication

    def _prepare_publication(self, publication):
        updates = {node: state["versions"][node] for state, nodes in publication["selected"] for node in nodes}
        self._channel.request("generation", job="publication", updates=updates)
        yield
        while True:
            result = self._channel.request("step", job="publication")["result"]
            if result["done"]:
                publication["generation"] = result["value"]
                publication["ready"] = True
                return
            yield

    def _publish(self, generation, selected):
        response = self._channel.request("publish", generation=generation)
        adoptions, handover = [], None
        for state, nodes in selected:
            state["remaining"].difference_update(nodes)
            ordered_nodes = sorted(nodes)
            counts = {node: state["published_counts"].get(node, len(state["instructions"][node]))
                      for node in ordered_nodes}
            adoption = {"scheduled": state["group"].timestamp.isoformat(),
                        "nodes": ordered_nodes, "instruction_counts": counts}
            # A receipt count alone cannot tell the attachment which planned
            # instruction was withheld; name the positions explicitly.
            applied, dropped = {}, {}
            for node in ordered_nodes:
                marks = state["handover_marks"].get(node, ())
                if not marks:
                    continue
                withheld = set(state["handover_gated"].get(node, ()))
                kept = [[index, handover] for index, handover in marks if index not in withheld]
                gone = [[index, handover] for index, handover in marks if index in withheld]
                if kept:
                    applied[node] = kept
                if gone:
                    dropped[node] = gone
            if applied:
                adoption["handover_applied"] = applied
            if dropped:
                adoption["handover_dropped"] = dropped
            intents = self._handover_activations.get(state["group"].timestamp) or {}
            if (applied or dropped) and intents:
                handover = [{"handover_id": handover_id, "attempt": attempt,
                             "status": self._handover_decisions.get((handover_id, attempt)),
                             "scheduled": state["group"].timestamp.isoformat()}
                            for handover_id, attempt in sorted(intents.items())]
            adoptions.append(adoption)
        self._record("route", generation=generation, adoptions=adoptions, handover=handover,
                     started=response["started"], activated=response["result"]["activated"],
                     completed=response["completed"])
        previous = response["result"]["previous"]
        if previous:
            self._maintenance.append(self._reclaim(previous))

    def _reclaim(self, generation):
        job = f"reclaim-{generation}"
        self._channel.request("reclaim", job=job, generation=generation)
        yield
        while not self._channel.request("step", job=job)["result"]["done"]:
            yield

    def _due(self, state):
        return self.origin + (state["group"].timestamp - self.start_time).total_seconds()

    @staticmethod
    def _advance(queue):
        work = queue.popleft()
        try:
            next(work)
            queue.append(work)
        except StopIteration:
            pass

    def stop(self):
        """Request a stop after the current backend call; close() releases resources."""
        self._stop_requested = True

    def run(self):
        if not self._prepared or self._ran:
            raise RuntimeError("prepare one Runner before its single run()")
        self._ran = True
        self.origin = time.monotonic()
        self._record("clock", origin=self.origin, start_time=self.start_time.isoformat())
        turn = 0
        while not self._exhausted or self._plan_queue.pending or self._pending or self._maintenance:
            if self._stop_requested:
                break
            if self._journal.error is not None:
                raise self._journal.error
            horizon = self.start_time + timedelta(seconds=time.monotonic() - self.origin + 30)
            self._receive(horizon)
            now = time.monotonic()
            self._advance_handover(now)
            for state in self._pending:
                if self._stop_requested or self._due(state) > now:
                    break
                if not state["links_done"]:
                    self._execute_links(state)
                if self.backend == "linux" and state["ready"] and state["remaining"]:
                    self._execute_linux(state)
            if self._stop_requested:
                continue
            publication = self._publication
            if publication and publication["ready"] and publication["due"] <= time.monotonic():
                self._publish(publication["generation"], publication["selected"])
                self._publication = None
            if self._stop_requested:
                continue
            self._pending = [state for state in self._pending
                             if not (state["links_done"] and state["ready"] and not state["remaining"])]
            if self.backend == "bpf":
                self._start_node_jobs()
                self._choose_publication(time.monotonic())
            # Fair bounded work: table writes cannot starve retirement, and a
            # large node table cannot block another node's ready update.
            work = []
            resource = next((state for state in self._pending if not state["ready"]), None)
            if resource:
                work.append(("single", resource["work"]))
            if self._node_jobs:
                work.append(("queue", self._node_jobs))
            if self._publication and not self._publication["ready"]:
                work.append(("single", self._publication["work"]))
            if self._maintenance:
                work.append(("queue", self._maintenance))
            if self._stop_requested:
                continue
            if work:
                kind, selected = work[turn % len(work)]
                if kind == "queue":
                    self._advance(selected)
                else:
                    next(selected, None)
                turn += 1
            else:
                delay = .01
                if self._pending:
                    delay = max(0, min(delay, self._due(self._pending[0]) - time.monotonic()))
                time.sleep(delay)
        self._record("stopped" if self._stop_requested else "drained", completed=time.monotonic())
        return self

    def close(self):
        errors = []
        if self._loader is not None:
            self._loader.shutdown(wait=True)
            self._loader = None
        if self._channel is not None:
            try:
                self._channel.close()
            except BaseException as error:
                errors.append(error)
            self._channel = None
        if self._journal is not None:
            try:
                self._journal.close()
            except BaseException as error:
                errors.append(error)
            self._journal = None
        if errors:
            raise ExceptionGroup("Runner close failed", errors)

    def __enter__(self):
        return self.prepare()

    def __exit__(self, kind, error, traceback):
        try:
            self.close()
        except BaseException as cleanup:
            if error is None:
                raise
            error.add_note(f"cleanup also failed: {cleanup}")
