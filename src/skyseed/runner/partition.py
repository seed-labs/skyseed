"""Select a worker's instructions from one globally compiled physical plan."""

from dataclasses import replace


class PlanPartition:
    # Linux bridge port numbers are bounded independently of its VLAN namespace.
    # A leaf needs one uplink in addition to the local endpoints for its VLANs.
    leaf_width = 512

    def leaf(self, vlan):
        return f"{self.bridge}-{(vlan - 1) // self.leaf_width:x}"

    def __init__(self, local_nodes, vlans, bridge):
        self.local_nodes = frozenset(local_nodes)
        self.vlans = vlans
        self.bridge = bridge

    def endpoints(self, edge):
        return tuple(n for n in edge if n in self.local_nodes)

    def select(self, plans):
        """Retain global link identities and compiled endpoint addresses on both VMs."""
        for plan in plans:

            def operations(sequence):
                if plan.stream == "route":
                    return tuple(op for op in sequence if op.target in self.local_nodes)
                return tuple(op for op in sequence if self.endpoints(op.target))

            targets = dict(plan.targets)
            targets["nodes"] = tuple(n for n in targets["nodes"] if n["node_id"] in self.local_nodes)
            targets["links"] = tuple(e for e in targets["links"] if self.endpoints(e["link_id"]))
            yield replace(
                plan,
                targets=targets,
                initial_operations=operations(plan.initial_operations),
                context_operations=operations(plan.context_operations),
                operations=operations(plan.operations),
            )

    def lower(self, plans):
        """Expand cross-kernel work after computing cold, replay or restart differences."""
        for plan in plans:
            if plan.stream == "route":
                yield plan
                continue

            def operations(sequence):
                for op in sequence:
                    if tuple(op.target) not in self.vlans:
                        yield op
                        continue
                    steps = tuple(self._local_steps(op))
                    if steps:
                        yield replace(op, instructions=steps)

            yield replace(
                plan,
                initial_operations=tuple(operations(plan.initial_operations)),
                context_operations=tuple(operations(plan.context_operations)),
                operations=tuple(operations(plan.operations)),
            )

    def _local_steps(self, op):
        for step in op.instructions:
            if step.node_id is not None:
                if step.node_id in self.local_nodes:
                    yield step
                continue
            if step.opcode == "link.unbind":
                yield step
                continue
            if step.opcode not in {"veth.create", "veth.delete", "link.activate"}:
                raise ValueError(f"unknown cross-VM instruction {step.opcode} for {op.target}")
            ends = step.parameters["endpoints"]
            left, right = ends if ends[0]["node_id"] in self.local_nodes else reversed(ends)
            p = dict(step.parameters, endpoints=[left])
            opcode = step.opcode
            if opcode == "veth.create":
                config = next(
                    i
                    for i in op.instructions
                    if i.opcode == "interface.configure" and i.node_id == left["node_id"]
                )
                vlan = self.vlans[tuple(op.target)]
                p.update(vlan=vlan, bridge=self.leaf(vlan), mtu=config.parameters["mtu"])
                opcode = "trunk.create"
            elif opcode == "link.activate":
                p["peer_mac"] = right["mac"]
                opcode = "trunk.activate"
            yield replace(step, opcode=opcode, parameters=p)
