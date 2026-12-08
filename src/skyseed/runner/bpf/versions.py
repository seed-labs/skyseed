"""Prepare node-local tables ahead of time and switch only their owners."""
from dataclasses import dataclass, field
import os
import struct

from . import kernel


@dataclass(eq=False)
class _RuleBank:
    slot: int
    fd: int
    # First value this bank missed, equal to the value still installed in it.
    dirty: dict = field(default_factory=dict)


class LabelVersions:
    def __init__(self, content):
        self.content = content
        self.objects = {}
        self.rules = {}
        self.local_rules = {}
        self.selected = {}
        self.tables = {}
        self.banks = {}
        self.free_banks = {}
        self.table_local = {}
        self.generations = {}
        self.retired = {}
        self.active = 0
        self.next_version = {}
        self.next_generation = 1
        self.batch_supported = True

    def add_node(self, node):
        if node in self.objects:
            return
        self.objects[node] = kernel.BpfObject(self.content)
        self.next_version[node] = 1
        self.banks[node] = set()
        self.free_banks[node] = []
        self.rules[node] = {}
        self.local_rules[node] = {}
        self.selected[node] = 0
        # One active table and up to two lookahead versions. Keep the outer
        # map's references stable for the whole lifetime of the node.
        for slot in (1, 2, 3):
            bank = _RuleBank(slot, kernel.create_map("ss_rules", 11, 12, 12, 1048576, flags=1))
            self.banks[node].add(bank)
            self.free_banks[node].append(bank)
            kernel.update(self.objects[node].maps["rule_versions"], slot, bank.fd)

    def bind(self, node, port, index, source_mac, peer_mac):
        value = struct.pack("=I", index)
        value += bytes.fromhex(source_mac.replace(":", ""))
        value += bytes.fromhex(peer_mac.replace(":", ""))
        kernel.update(self.objects[node].maps["port_bindings"], port, value)

    def unbind(self, node, port):
        kernel.delete(self.objects[node].maps["port_bindings"], port)

    def prepare_node(self, node, instructions, *, unit_size=64):
        """Prepare one node independently, preserving that node's update order."""
        rules, local_rules = self.rules[node], self.local_rules[node]
        before = {}
        for instruction in instructions:
            parameters = instruction["parameters"]
            key = bytes.fromhex(parameters["key_hex_le"])
            value = bytes.fromhex(parameters["value_hex_le"])
            # Compiler's portable table bytes are little endian for integer fields.
            if os.sys.byteorder != "little":
                key = struct.pack("=I", struct.unpack("<I", key[:4])[0]) + key[4:]
                value = struct.pack("=III", *struct.unpack("<III", value))
            before.setdefault(key, rules.get(key))
            if parameters["kind"] == "withdraw":
                rules.pop(key, None)
                local_rules.pop(key, None)
            else:
                rules[key] = value
                if parameters["action"] in ("deliver", "pop_deliver"):
                    local_rules[key] = parameters["prefix"]
                else:
                    local_rules.pop(key, None)
        version = self.next_version[node]
        self.next_version[node] += 1
        # A bank can be updated again after its former version has no readers.
        # Track writes missed by each bank while it was active, prepared or idle.
        for bank in self.banks[node]:
            for key, previous in before.items():
                bank.dirty.setdefault(key, previous)
        while not self.free_banks[node]:
            # A displaced version may still have a reader. The scheduler runs
            # reclamation between preparation slices.
            yield
        bank = self.free_banks[node].pop()
        keys = list(bank.dirty)
        key = (node, version)
        self.tables[key] = bank
        self.table_local[key] = set(local_rules.values())
        for offset in range(0, len(keys), unit_size):
            entries = []
            for rule_key in keys[offset:offset + unit_size]:
                desired = rules.get(rule_key)
                if desired == bank.dirty[rule_key]:
                    continue
                if desired is not None:
                    entries.append((rule_key, desired))
                else:
                    kernel.delete(bank.fd, rule_key)
            self.batch_supported = kernel.write_entries(bank.fd, entries, batch=self.batch_supported)
            if offset + unit_size < len(keys):
                yield
        bank.dirty.clear()
        return version

    def generation(self, updates, *, unit_size=64):
        """Stage just this ready set. Each program still sees its current table."""
        generation = self.next_generation
        self.next_generation += 1
        self.generations[generation] = updates
        for index, (node, version) in enumerate(updates.items(), 1):
            maps = self.objects[node].maps
            kernel.update(maps["node_versions"], version, self.tables[node, version].slot)
            kernel.update(maps["generation_readers"], version, bytes(8))
            if index % unit_size == 0:
                yield
        return generation

    def prepare(self, instructions):
        """Initial-state convenience; scheduled work uses independent node jobs."""
        nodes = {}
        for instruction in instructions:
            nodes.setdefault(instruction["node_id"], []).append(instruction)
        updates = {}
        for index, (node, operations) in enumerate(nodes.items(), 1):
            updates[node] = yield from self.prepare_node(node, operations)
            if index % 64 == 0:
                yield
        return (yield from self.generation(updates))

    def publish(self, generation):
        replaced = []
        for node, version in self.generations.pop(generation).items():
            old = self.selected[node]
            kernel.update(self.objects[node].maps["active_generation"], 0, version)
            self.selected[node] = version
            if old:
                replaced.append((node, old))
        previous = self.active
        self.active = generation
        if replaced:
            self.retired[previous] = replaced
            return previous
        return 0

    def reclaim(self, generation, *, unit_size=64):
        """Wait out readers of each displaced version, even when another node stayed put."""
        for index, (node, version) in enumerate(self.retired.pop(generation), 1):
            maps = self.objects[node].maps
            while int.from_bytes(kernel.lookup(maps["generation_readers"], version, 8), os.sys.byteorder):
                yield
            kernel.delete(maps["node_versions"], version)
            kernel.delete(maps["generation_readers"], version)
            key = (node, version)
            bank = self.tables.pop(key)
            self.free_banks[node].append(bank)
            del self.table_local[key]
            if index % unit_size == 0:
                yield

    def close(self):
        for banks in self.banks.values():
            for bank in banks:
                os.close(bank.fd)
        self.banks.clear()
        self.free_banks.clear()
        self.tables.clear()
        for obj in self.objects.values():
            obj.close()
        self.objects.clear()
