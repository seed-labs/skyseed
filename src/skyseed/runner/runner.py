"""Apply prepared PhysicalPlans on one monotonic clock."""
from collections import Counter, defaultdict, deque
from bisect import insort
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
import json
from itertools import chain
import sys
from pathlib import Path
from queue import Queue, Empty
from threading import Condition, Thread
import time

from ..pc.compiler.bpf.compile_program import compile_label_program
from .deployment import Deployment
from .execution_process import CommandChannel
from .plan_queue import PlanQueue, instruction_record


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


class _TimedLinks:
    """One ordered link writer. BPF table preparation and adoption stay on the control thread."""

    def __init__(self, runner):
        self.runner = runner
        self.condition = Condition()
        self.pending = []
        self.closing = False
        self.error = None
        self.worker = Thread(target=self._run, name="skyseed-timed-links")

    def submit(self, state):
        with self.condition:
            insort(self.pending, state, key=lambda row: (row["group"].timestamp, row["id"]))
            self.condition.notify()

    def wake(self):
        with self.condition:
            self.condition.notify()

    def _run(self):
        try:
            while True:
                with self.condition:
                    if self.closing or self.runner._stop_requested:
                        return
                    delay = None
                    for index, state in enumerate(self.pending):
                        delay = self.runner._due(state) - time.monotonic()
                        if delay > 0:
                            break
                        if state["ready"] or any(self.runner._link_ready(op.target)
                                                 for op, _ in state["link_remaining"]):
                            break
                    else:
                        self.condition.wait()
                        continue
                    if delay > 0:
                        self.condition.wait(delay)
                        continue
                    self.pending.pop(index)
                self.runner._execute_links(state)
                if not state["links_done"]:
                    self.submit(state)
        except BaseException as error:
            self.error = error

    def close(self):
        with self.condition:
            self.closing = True
            self.condition.notify()
        self.worker.join()


class Runner:
    """Prepare once, run consecutive plan intervals, and explicitly release resources.

    Deployment lifecycle stays with the caller. run() drains the accepted plan
    interval and leaves the last network state in place until close(). stop()
    ends scheduling early after the current call, retaining actual receipts.
    """
    def __init__(self, plans, deployment, *, output, store=None, program=None):
        self.deployment = deployment if isinstance(deployment, Deployment) else Deployment(deployment)
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        self.store, self.program = store, program
        self._plans = iter(plans)
        self._channel = self._journal = self._loader = self._next = None
        self._pending = []
        self._plan_queue = PlanQueue()
        self._maintenance = deque()
        self._node_jobs = deque()
        self._busy_nodes = set()
        self._changed_routes = set()
        self._ready_groups = None
        self._publication = None
        self._nodes = {}
        self._prefixes = set()
        self._serial = 0
        self.origin = self.start_time = self.backend = None
        self._prepared = self._ran = self._exhausted = False
        self._stop_requested = False
        self._waiting = False
        self._timed_links = None

    def _record(self, kind, **fields):
        self._journal.append({"kind": kind, **fields})

    def _read(self):
        return next(self._plans, None)

    def _receive(self, horizon):
        """Decode ahead independently; an unavailable successor blocks no known work."""
        if self._next is not None and self._next.done():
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

    def _known_through(self, timestamp):
        if self._exhausted or self._plan_queue.previous_start >= timestamp:
            return True
        if self._next is not None and self._next.done():
            plan = self._next.result()
            return plan is None or plan.start_time >= timestamp
        return False

    def _enqueue(self, group):
        self._serial += 1
        by_node = {}
        for operation in group.routes:
            by_node.setdefault(operation.target, []).extend(
                instruction_record(item) for item in operation.instructions)
        state = {
            "group": group,
            "id": self._serial,
            "ready": False,
            "links_done": False,
            "remaining": set(by_node),
            "instructions": by_node,
            "versions": {},
            "started_nodes": set(),
            "link_remaining": [
                (operation, [instruction_record(item) for item in operation.instructions])
                for operation in group.links
            ],
        }
        state["work"] = self._prepare_resources(state)
        insort(self._pending, state, key=lambda item: (item["group"].timestamp, item["id"]))

        if self._timed_links is not None and group.links:
            self._timed_links.submit(state)

    def _physical_target(self, identity, target):
        container = self._containers[target["service"]]
        labels = container["Config"]["Labels"]
        actual = labels.get("org.seedsecuritylabs.seedemu.meta.skyseed.scene_id")
        if actual != identity or not container["State"]["Running"]:
            raise ValueError(f"deployment does not match planned node {identity}")
        expected = {address for _, address in target["static_addresses"]}
        actual_addresses = {item["IPAddress"] for item in container["NetworkSettings"]["Networks"].values()}
        if not expected <= actual_addresses:
            raise ValueError(f"deployment static addresses differ at {identity}")
        return {**target, "pid": container["State"]["Pid"]}

    def _prepare_resources(self, state):
        group = state["group"]
        new_nodes = []
        for identity, target in group.targets.items():
            if identity in self._nodes:
                if self._nodes[identity] != target:
                    raise ValueError(f"changed physical node target {identity}")
                continue
            self._channel.request("nodes", targets=[self._physical_target(identity, target)])
            self._nodes[identity] = target
            if self._timed_links is not None:
                self._timed_links.wake()
            new_nodes.append(identity)
            yield
        added_prefixes = group.prefixes - self._prefixes
        if self.backend == "bpf":
            if new_nodes and self._prefixes:
                self._channel.request("prefixes", prefixes=sorted(self._prefixes), nodes=new_nodes)
                yield
            if added_prefixes:
                self._channel.request("prefixes", prefixes=sorted(added_prefixes))
                yield
        self._prefixes.update(group.prefixes)
        state["ready"] = True
        if self._timed_links is not None:
            self._timed_links.wake()
        self._record("available", scheduled=group.timestamp.isoformat(), completed=time.monotonic(),
                     nodes=len(group.targets), link_operations=len(group.links), route_operations=len(group.routes))
        yield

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
        begun = time.monotonic()
        try:
            self._loader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skyseed-plan-reader")
            self._next = self._loader.submit(self._read)
            # Before starting the clock, establish the complete initial group.
            # Only this preparation boundary waits for the next batch start.
            self._collect_start()
            self._containers = {}
            batches = iter(self.deployment.ready_batches())
            with ExitStack() as startup:
                close_batches = getattr(batches, "close", None)
                if close_batches is not None:
                    startup.callback(close_batches)
                first_batch = next(batches)
                image = next(iter(first_batch.values()))["Config"]["Image"]
                program = self.program
                if self.backend == "bpf" and program is None:
                    program = compile_label_program()
                self._channel = CommandChannel(image, self.backend, program, self.output / "helper.log")
                self._enqueue(self._plan_queue.pop())
                self._restore_initial(self._pending.pop(0), chain((first_batch,), batches))
            self._prepared = True
            self._record("ready", started=begun, completed=time.monotonic(), start_time=self.start_time.isoformat())
        except BaseException as error:
            try:
                self.close()
            except BaseException as cleanup:
                error.add_note(f"cleanup also failed: {cleanup}")
            raise
        return self

    def _restore_initial(self, state, batches):
        group = state["group"]
        services = {target["service"]: node for node, target in group.targets.items()}
        edges = state["link_remaining"]
        incident = defaultdict(list)
        for index, (operation, _) in enumerate(edges):
            for node in set(self.deployment.local_endpoints(operation.target)):
                incident[node].append(index)
        routes = defaultdict(list)
        for operation in group.routes:
            routes[operation.target].append(operation)
        self._prefixes.update(group.prefixes)
        prefixes = sorted(self._prefixes)
        links_done = routes_done = 0
        last_report = None

        def report(force=False):
            nonlocal last_report
            now = time.monotonic()
            if force or last_report is None or now - last_report >= 10:
                counts = dict(nodes=len(self._nodes), total_nodes=len(services),
                              links=links_done, total_links=len(edges),
                              routes=routes_done, total_routes=len(group.routes))
                self._record("preparing", completed=now, **counts)
                print(f"SkySEED prepare  nodes {len(self._nodes)}/{len(services)}  "
                      f"links {links_done}/{len(edges)}  routes {routes_done}/{len(group.routes)}",
                      file=sys.stderr, flush=True)
                last_report = now

        report()
        for batch in batches:
            before_links, before_routes = links_done, routes_done
            self._containers.update(batch)
            nodes = [services[service] for service in batch if service in services
                     and services[service] not in self._nodes]
            for offset in range(0, len(nodes), 32):
                if self._stop_requested:
                    raise InterruptedError("Runner preparation stopped")
                chunk = nodes[offset:offset + 32]
                self._channel.request("nodes", targets=[
                    self._physical_target(node, group.targets[node]) for node in chunk])
                self._nodes.update((node, group.targets[node]) for node in chunk)
                if self.backend == "bpf" and prefixes:
                    self._channel.request("prefixes", prefixes=prefixes, nodes=chunk)
                # An edge becomes eligible on arrival of its last endpoint.
                for index in sorted({i for node in chunk for i in incident.pop(node, ())}):
                    operation, instructions = edges[index]
                    if self._link_ready(operation.target):
                        self._apply_link(operation, instructions)
                        links_done += 1
                ready = set(chunk).intersection(state["remaining"])
                if ready and self.backend == "bpf":
                    self._restore_tables(state, [node for node in chunk if node in ready])
                elif ready:
                    for node in chunk:
                        for operation in routes[node]:
                            self._apply_linux(operation)
                    state["remaining"].difference_update(ready)
                routes_done += sum(len(routes[node]) for node in ready)
                report()
            if nodes:
                identifiers = (min(nodes), max(nodes))
                self._record("batch_ready", completed=time.monotonic(), first=identifiers[0], last=identifiers[1],
                             nodes=len(nodes), links=links_done-before_links, routes=routes_done-before_routes)
                print(f"  {identifiers[0]} … {identifiers[1]}  "
                      f"+{len(nodes)} nodes  +{links_done-before_links} links  +{routes_done-before_routes} routes",
                      file=sys.stderr, flush=True)
        if len(self._nodes) != len(services) or links_done != len(edges) or state["remaining"]:
            missing = sorted(group.targets.keys() - self._nodes.keys())
            raise ValueError(f"incomplete initial deployment: missing nodes {missing[:10]}, "
                             f"links {links_done}/{len(edges)}, pending route owners {len(state['remaining'])}")
        report(force=True)
        self._record("available", scheduled=group.timestamp.isoformat(), completed=time.monotonic(),
                     nodes=len(services), link_operations=links_done, route_operations=routes_done)

    def _restore_tables(self, state, nodes):
        instructions = [item for node in nodes for item in state["instructions"][node]]
        self._channel.request("prepare", job="initial", instructions=instructions)
        while True:
            result = self._channel.request("step", job="initial")["result"]
            if result["done"]:
                self._publish(result["value"], [(state, set(nodes))])
                return

    def _apply_link(self, operation, instructions):
        response = self._channel.request("apply", instructions=instructions)
        self._record_link(operation, response["started"], response["completed"])

    def _record_link(self, operation, started, completed):
        self._record("link", scheduled=operation.timestamp.isoformat(), target=operation.target,
                     operation=operation.kind, started=started, activated=completed, completed=completed)

    def _link_ready(self, edge):
        return all(node in self._nodes for node in self.deployment.local_endpoints(edge))

    def _can_batch_update(self, operation, instructions):
        return (self.backend == "bpf" and operation.kind == "update" and instructions
                and self._link_ready(operation.target)
                and all(item["opcode"] == "netem.replace" for item in instructions))

    def _can_group_withdraw(self, operation, instructions):
        return (self.backend == "bpf" and operation.kind == "withdraw"
                and all(node in self._nodes for node in operation.target)
                and [item["opcode"] for item in instructions] == ["link.unbind", "veth.delete"])

    def _withdraw_links(self, entries):
        # All entries are consecutive withdrawals at the same instant. Keeping
        # creates and updates as barriers also preserves same-link dependencies.
        degree = Counter(node for operation, _ in entries for node in operation.target)
        by_owner = defaultdict(list)
        for entry in entries:
            owner = max(entry[0].target, key=degree.__getitem__)
            by_owner[owner].append(entry)
        for owner, group in by_owner.items():
            for offset in range(0, len(group), 32):
                if self._stop_requested or (self._timed_links is not None and self._timed_links.closing):
                    return False
                batch = group[offset:offset + 32]
                if len(batch) == 1:
                    self._apply_link(*batch[0])
                    continue
                response = self._channel.request("withdraw_together", owner=owner,
                                                 groups=[instructions for _, instructions in batch])
                for operation, _ in batch:
                    self._record_link(operation, response["started"], response["completed"])
        return True

    def _execute_links(self, state):
        waiting = []
        remaining = deque(state["link_remaining"])
        while remaining:
            if self._stop_requested or (self._timed_links is not None and self._timed_links.closing):
                return
            operation, instructions = remaining.popleft()
            if not self._link_ready(operation.target):
                waiting.append((operation, instructions))
                continue
            batch = [(operation, instructions)]
            if self._can_group_withdraw(operation, instructions):
                while remaining and self._can_group_withdraw(*remaining[0]):
                    batch.append(remaining.popleft())
                if not self._withdraw_links(batch):
                    return
                continue
            if self._can_batch_update(operation, instructions):
                while remaining and len(batch) < 8 and self._can_batch_update(*remaining[0]):
                    batch.append(remaining.popleft())
            if len(batch) == 1:
                self._apply_link(operation, instructions)
            else:
                until = time.monotonic() + .005
                result = self._channel.request("apply_updates", until=until,
                                               groups=[items for _, items in batch])["result"]
                for (entry, _), (started, completed) in zip(batch, result["receipts"]):
                    self._record_link(entry, started, completed)
                if result.get("error"):
                    raise RuntimeError(result["error"])
                remaining.extendleft(reversed(batch[len(result["receipts"]):]))
        state["link_remaining"] = waiting
        state["links_done"] = not waiting

    def _apply_linux(self, operation):
        response = self._channel.request("apply", instructions=[
            instruction_record(item) for item in operation.instructions])
        self._record("route", scheduled=operation.timestamp.isoformat(), target=operation.target,
                     operation=operation.kind, started=response["started"],
                     activated=response["completed"], completed=response["completed"])

    def _execute_linux(self, state):
        for operation in state["group"].routes:
            if self._stop_requested:
                return
            self._apply_linux(operation)
        state["remaining"].clear()

    def _prepare_node(self, state, node):
        job = f"table-{state['id']}-{node}"
        request = {"job": job, "node": node, "instructions": state["instructions"][node]}
        while True:
            result = yield request
            if result["done"]:
                state["versions"][node] = result["value"]
                self._record("prepared", scheduled=state["group"].timestamp.isoformat(),
                             node=node, version=result["value"], completed=result["completed"])
                self._busy_nodes.remove(node)
                self._changed_routes.add(node)
                return
            request = {"job": job}
            yield

    def _advance_node_jobs(self):
        # One bounded slice per node. A large table yields without holding up a peer.
        tasks = [self._node_jobs.popleft() for _ in range(min(32, len(self._node_jobs)))]
        results = self._channel.request("node_slice", jobs=[next(task) for task in tasks])["result"]
        for task, result in zip(tasks, results, strict=True):
            try:
                task.send(result)
            except StopIteration:
                continue
            self._node_jobs.append(task)

    def _admit_node_jobs(self):
        groups = tuple((state["id"], state["ready"]) for state in self._pending)
        if groups != self._ready_groups:
            self._start_node_jobs()
            self._ready_groups = groups
        else:
            for node in self._changed_routes - self._busy_nodes:
                prepared = 0
                for state in self._pending:
                    if node not in state["remaining"]:
                        continue
                    if node not in state["started_nodes"]:
                        if state["ready"] and prepared < 2:
                            state["started_nodes"].add(node)
                            self._busy_nodes.add(node)
                            self._node_jobs.append(self._prepare_node(state, node))
                        break
                    if node not in state["versions"]:
                        break
                    prepared += 1
        self._changed_routes.clear()

    def _start_node_jobs(self):
        earlier = set()
        prepared = {}
        for state in self._pending:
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

    def _publish_if_due(self):
        publication = self._publication
        if (publication and publication["ready"] and not self._stop_requested
                and publication["due"] <= time.monotonic()):
            self._publish(publication["generation"], publication["selected"])
            self._publication = None

    def _publish(self, generation, selected):
        response = self._channel.request("publish", generation=generation)
        adoptions = []
        for state, nodes in selected:
            state["remaining"].difference_update(nodes)
            self._changed_routes.update(nodes)
            ordered_nodes = sorted(nodes)
            counts = {node: len(state["instructions"][node]) for node in ordered_nodes}
            adoptions.append({"scheduled": state["group"].timestamp.isoformat(),
                              "nodes": ordered_nodes, "instruction_counts": counts})
        self._record("route", generation=generation, adoptions=adoptions,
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
        if self._timed_links is not None:
            self._timed_links.wake()

    def _collect_start(self):
        while True:
            following = self._next.result()
            if following is None or following.start_time > self.start_time:
                return
            self._plan_queue.accept(following)
            self._next = self._loader.submit(self._read)

    def _successor(self, plans, *, replay=False):
        if not self._waiting or self._channel is None or self._stop_requested:
            raise RuntimeError("a successor requires an open, drained Runner")
        source = iter(plans)
        first = next(source, None)
        if first is None:
            raise ValueError("an empty successor has no interval")
        boundary = self._plan_queue.final_end
        if first.start_time < boundary:
            raise ValueError(f"successor starts before the drained interval ends at {boundary}")
        if replay and first.start_time != boundary:
            raise ValueError(f"replay must start at the prior interval boundary {boundary}")
        self._plan_queue.accept(first)
        self.start_time = boundary
        self._plans = source
        self._next = self._loader.submit(self._read)
        self._exhausted = False
        self._waiting = False

    def prepare_replay(self, plans):
        """Apply the replay's boundary delta off-clock. Call run() after observers are ready."""
        begun = time.monotonic()
        self._successor(plans, replay=True)
        self._record("replay_prepare", start_time=self.start_time.isoformat(), started=begun)
        self._collect_start()
        self._enqueue(self._plan_queue.pop())
        state = self._pending.pop()
        for _ in state["work"]:
            pass
        if self.backend == "bpf":
            owners = sorted(state["remaining"])
            with ThreadPoolExecutor(1, thread_name_prefix="skyseed-replay-links") as pool:
                links = pool.submit(self._execute_links, state)
                try:
                    for offset in range(0, len(owners), 128):
                        if self._stop_requested:
                            raise InterruptedError("replay preparation stopped")
                        if links.done():
                            links.result()
                        self._restore_tables(state, owners[offset:offset + 128])
                    while self._maintenance:
                        self._advance(self._maintenance)
                    links.result()
                except BaseException:
                    self.stop()
                    raise
        else:
            self._execute_links(state)
            self._execute_linux(state)
        if self._stop_requested:
            raise InterruptedError("replay preparation stopped")
        if not state["links_done"] or state["remaining"]:
            raise RuntimeError("replay boundary has unresolved targets")
        self._record("replay_ready", start_time=self.start_time.isoformat(), started=begun,
                     completed=time.monotonic(), links=len(state["group"].links), routes=len(state["group"].routes))
        self._ran = False
        return self

    def run(self, plans=None, *, origin=None):
        """Run a prepared interval, optionally at a prearranged local monotonic instant."""
        if not self._prepared or self._channel is None or self._stop_requested:
            raise RuntimeError("an open, prepared Runner is required")
        if plans is not None:
            self._successor(plans)
        elif self._ran:
            raise RuntimeError("supply successor plans to resume a drained Runner")
        self._ran = True
        self._waiting = False
        self.origin = time.monotonic() if origin is None else origin
        while (remaining := self.origin - time.monotonic()) > 0 and not self._stop_requested:
            time.sleep(min(.1, remaining))
        self._record("clock", origin=self.origin, start_time=self.start_time.isoformat())
        worker = _TimedLinks(self) if self.backend == "bpf" else None
        self._timed_links = worker
        if worker is not None:
            worker.worker.start()
        try:
            self._run_interval()
        finally:
            if worker is not None:
                worker.close()
                self._timed_links = None
        if worker is not None and worker.error is not None:
            raise worker.error
        self._record("stopped" if self._stop_requested else "drained", completed=time.monotonic())
        self._waiting = not self._stop_requested
        return self

    def _run_interval(self):
        turn = 0
        while not self._exhausted or self._plan_queue.pending or self._pending or self._maintenance:
            if self._stop_requested:
                break
            if self._timed_links is not None and self._timed_links.error is not None:
                raise self._timed_links.error
            if self._journal.error is not None:
                raise self._journal.error
            horizon = self.start_time + timedelta(seconds=time.monotonic() - self.origin + 30)
            self._receive(horizon)
            now = time.monotonic()
            for state in self._pending:
                if self._stop_requested or self._due(state) > now:
                    break
                if self.backend == "linux":
                    if not state["links_done"]:
                        self._execute_links(state)
                    if state["ready"] and state["remaining"]:
                        self._execute_linux(state)
                elif not state["group"].links:
                    state["links_done"] = True
            if self._stop_requested:
                continue
            self._publish_if_due()
            if self._stop_requested:
                continue
            self._pending = [state for state in self._pending
                             if not (state["links_done"] and state["ready"] and not state["remaining"])]
            if self.backend == "bpf":
                self._admit_node_jobs()
                self._choose_publication(time.monotonic())
            # Fair bounded work: table writes cannot starve retirement, and a
            # large node table cannot block another node's ready update.
            work = []
            resource = next((state for state in self._pending if not state["ready"]), None)
            if resource:
                work.append(("single", resource["work"]))
            if self._node_jobs:
                work.append(("nodes", self._node_jobs))
            if self._publication and not self._publication["ready"]:
                work.append(("single", self._publication["work"]))
            if self._maintenance:
                work.append(("queue", self._maintenance))
            if self._stop_requested:
                continue
            if work:
                kind, selected = work[turn % len(work)]
                if kind == "nodes":
                    self._advance_node_jobs()
                elif kind == "queue":
                    self._advance(selected)
                else:
                    next(selected, None)
                turn += 1
            else:
                now = time.monotonic()
                future = next((self._due(state) for state in self._pending if self._due(state) > now), now + .01)
                time.sleep(min(.01, future - now))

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
