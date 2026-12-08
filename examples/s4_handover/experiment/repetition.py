"""Repeat saved physical plans on a forward-only clock, retaining live nodes.

This manual experiment jumps back to its initial topology at each boundary.
It is not orbital propagation beyond the saved interval or a Runner clock reset.
"""
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
import json

from skyseed.pc.compiler import BackendInstruction, PhysicalOperation


class RepeatedPlans:
    def __init__(self, plans):
        self.plans = tuple(plans)
        self.start = self.plans[0].start_time
        self.period = max(plan.end_time for plan in self.plans) - self.start
        self.seconds = self.period.total_seconds()
        self.initial = {"link": {}, "route": {}}
        self.last = {"link": {}, "route": {}}
        for stream, operation in self.delivered(self.plans, restoring=True):
            self._apply(self.last[stream], stream, operation)
            if operation.timestamp == self.start:
                self._apply(self.initial[stream], stream, operation)
        self.boundaries = self.difference(self.last, self.initial)

    @staticmethod
    def delivered(plans, *, restoring):
        seen = set()
        for plan in plans:
            operations = plan.operations
            if restoring and plan.stream not in seen:
                operations = sorted((*plan.initial_operations, *plan.context_operations, *operations),
                                    key=lambda item: item.timestamp)
            seen.add(plan.stream)
            for operation in operations:
                yield plan.stream, operation

    def zero(self, scene):
        """Keep the initially feasible forward/back neighbours of each physical orbit."""
        planes = defaultdict(list)
        for satellite in scene.get_satellites():
            if satellite.orbit is not None:
                planes[satellite.orbit.group_id].append((satellite.mean_anomaly_deg % 360, satellite.node_id))
        ring = {}
        for plane in planes.values():
            ordered = [node for _, node in sorted(plane)]
            for a, b in zip(ordered, ordered[1:] + ordered[:1]):
                edge = tuple(sorted((a, b)))
                if edge in self.initial["link"]:
                    ring[edge] = self.initial["link"][edge]
        return {"link": ring, "route": {}}

    def difference(self, current, desired):
        boundaries = {"link": [], "route": []}
        # Separately compiled files may assign a different logical port or /31
        # to the same pair. Release every obsolete binding before creating any.
        rebuild = set()
        for edge in current["link"].keys() & desired["link"].keys():
            old, new = current["link"][edge], desired["link"][edge]
            if old is not new and tuple(i for i in old if i.opcode != "netem.replace") != tuple(
                    i for i in new if i.opcode != "netem.replace"):
                rebuild.add(edge)
        for identity, instructions in current["link"].items():
            if identity not in desired["link"] or identity in rebuild:
                target = next(i.parameters for i in instructions if i.opcode == "veth.create")
                resource = "link:" + json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
                remove = (BackendInstruction("link.unbind", None, {"resource": resource}),
                          BackendInstruction("veth.delete", None, target))
                boundaries["link"].append(PhysicalOperation(self.start, "withdraw", identity, remove))
        for identity, instructions in desired["link"].items():
            previous = current["link"].get(identity)
            if previous is None or identity in rebuild:
                kind, changes = "establish", instructions
            else:
                kind = "update"
                changes = tuple(item for item in instructions if item.opcode == "netem.replace"
                                and item not in previous)
            if changes:
                boundaries["link"].append(PhysicalOperation(self.start, kind, identity, changes))
        for key, instruction in current["route"].items():
            if key not in desired["route"]:
                boundaries["route"].append(self._rule_operation(instruction, "withdraw"))
        for key, instruction in desired["route"].items():
            previous = current["route"].get(key)
            if previous is instruction:
                continue
            after = dict(instruction.parameters)
            before = {} if previous is None else dict(previous.parameters)
            after.pop("kind")
            before.pop("kind", None)
            if after != before:
                kind = "install" if previous is None else "replace"
                boundaries["route"].append(self._rule_operation(instruction, kind))
        return boundaries

    def restart(self, current, zero, boundary):
        """One off-clock instant, encoded as the smallest ordinary half-open interval."""
        changes = self.difference(current, zero)
        end = boundary + timedelta(microseconds=1)
        for stream, operations in changes.items():
            if operations or stream == "link":
                yield replace(self.plans[0], start_time=boundary, end_time=end, stream=stream,
                              targets={"nodes": (), "links": (), "destinations": ()},
                              initial_operations=(), context_operations=(),
                              operations=tuple(replace(op, timestamp=boundary) for op in operations))

    def cold(self, zero):
        # Prepare may pipeline registration by orbit. The two lists still define
        # empty -> backbone -> t0, with each real interface created exactly once.
        backbone = tuple(PhysicalOperation(self.start, "establish", edge, instructions)
                         for edge, instructions in zero["link"].items())
        additions = tuple(PhysicalOperation(self.start, "establish", edge, instructions)
                          for edge, instructions in self.initial["link"].items() if edge not in zero["link"])
        first = True
        for plan in self.plans:
            if plan.stream == "link" and plan.start_time == self.start:
                interior = tuple(op for op in plan.operations if op.timestamp != self.start)
                context = tuple(op for op in plan.context_operations if op.timestamp != self.start)
                plan = replace(plan, initial_operations=backbone if first else (), context_operations=context,
                               operations=(*additions, *interior) if first else interior)
                first = False
            yield plan

    @staticmethod
    def _apply(state, stream, operation):
        if stream == "link":
            if operation.kind == "withdraw":
                state.pop(operation.target, None)
            elif operation.kind == "establish":
                state[operation.target] = operation.instructions
            else:
                updates = {(item.opcode, item.node_id): item for item in operation.instructions}
                state[operation.target] = tuple(updates.get((item.opcode, item.node_id), item)
                                                for item in state[operation.target])
        else:
            for instruction in operation.instructions:
                parameters = instruction.parameters
                match = parameters.get("match") or ("prefix", parameters["prefix"])
                key = instruction.node_id, tuple(match)
                if parameters["kind"] == "withdraw":
                    state.pop(key, None)
                else:
                    state[key] = instruction

    def _rule_operation(self, instruction, kind):
        instruction = replace(instruction, parameters={**instruction.parameters, "kind": kind})
        return PhysicalOperation(self.start, kind, instruction.node_id, (instruction,))

    def cycle(self, index):
        if index == 0:
            yield from self.plans
            return
        yield from self.window(self.start + self.period * index, self.boundaries)

    def window(self, boundary, changes):
        offset = boundary - self.start
        starts = {p.stream for p in self.plans if p.start_time == self.start}
        for stream, operations in changes.items():
            if operations and stream not in starts:
                yield replace(self.plans[0], start_time=boundary, end_time=self.plans[0].end_time + offset,
                              stream=stream, targets={"nodes": (), "links": (), "destinations": ()},
                              initial_operations=(), context_operations=(),
                              operations=tuple(replace(op,timestamp=boundary) for op in operations))
        seen = set()
        for plan in self.plans:
            operations = plan.operations
            if plan.stream not in seen:
                operations = (*plan.context_operations, *operations)
                if plan.start_time > self.start:
                    operations = (*plan.initial_operations, *operations)
            if plan.start_time == self.start:
                operations = tuple(op for op in operations if op.timestamp != self.start)
                if plan.stream not in seen:
                    operations = (*changes[plan.stream], *operations)
            seen.add(plan.stream)
            operations = sorted(operations, key=lambda item: item.timestamp)
            yield replace(plan, start_time=plan.start_time + offset, end_time=plan.end_time + offset,
                          initial_operations=(), context_operations=(),
                          operations=tuple(replace(item, timestamp=item.timestamp + offset) if offset else item
                                           for item in operations))

    def iterate(self, *, cycles=None):
        index = 0
        while cycles is None or index < cycles:
            yield from self.cycle(index)
            index += 1
