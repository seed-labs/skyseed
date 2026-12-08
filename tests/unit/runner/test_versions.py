import struct
import sys
from types import SimpleNamespace

from skyseed.pc.compiler.bpf import encode_rule
from skyseed.runner.bpf import versions


def finish(work):
    while True:
        try:
            next(work)
        except StopIteration as result:
            return result.value


class Maps:
    def __init__(self):
        self.values = {}
        self.next_fd = 10
        self.touched = set()
        self.rule_fds = set()

    def create(self, *args, **kwargs):
        self.next_fd += 1
        self.values[self.next_fd] = {}
        if args and args[0] == "ss_rules":
            self.rule_fds.add(self.next_fd)
        return self.next_fd

    def update(self, fd, key, value):
        self.touched.add(fd)
        self.values[fd][key] = value

    def delete(self, fd, key):
        if fd in self.rule_fds:
            assert key in self.values[fd], "redundant deletion in an already empty bank slot"
        self.touched.add(fd)
        self.values[fd].pop(key, None)

    def write(self, fd, entries, **kwargs):
        assert all(self.values[fd].get(k) != v for k, v in entries), "identical inactive-bank entry"
        self.touched.add(fd)
        self.values[fd].update(entries)
        return True

    def lookup(self, fd, key, size):
        return self.values[fd].get(key)

    def object(self, content):
        maps = {name: self.create() for name in ("rule_versions", "node_versions", "port_bindings")}
        maps.update({name: self.create() for name in ("active_generation", "generation_readers")})
        return SimpleNamespace(maps=maps, close=lambda: None)


def rule(node, label):
    key, value = encode_rule(("prefix", "192.0.2.0/24"), "push", 1, label)
    return {"node_id": node, "parameters": {"key_hex_le": key.hex(), "value_hex_le": value.hex(),
            "action": "push", "kind": "install", "prefix": "192.0.2.0/24"}}


def test_retirement_waits_for_readers_and_unchanged_nodes_reuse_versions(monkeypatch):
    maps = Maps()
    monkeypatch.setattr(versions.kernel, "create_map", maps.create)
    monkeypatch.setattr(versions.kernel, "update", maps.update)
    monkeypatch.setattr(versions.kernel, "delete", maps.delete)
    monkeypatch.setattr(versions.kernel, "write_entries", maps.write)
    monkeypatch.setattr(versions.kernel, "lookup", maps.lookup)
    monkeypatch.setattr(versions.kernel, "BpfObject", maps.object)
    closed = []
    monkeypatch.setattr(versions, "os", SimpleNamespace(sys=sys, close=closed.append))
    owner = versions.LabelVersions(b"test")
    owner.add_node("a")
    owner.add_node("b")
    first = finish(owner.prepare([rule("a", 20), rule("b", 30)]))
    owner.publish(first)
    a_old, b_old = owner.selected["a"], owner.selected["b"]
    a_fd = owner.tables["a", a_old].fd
    maps.touched.clear()
    b_maps = set(owner.objects["b"].maps.values()) | {owner.tables["b", b_old].fd}
    a_outer = owner.objects["a"].maps["rule_versions"]
    assert len(maps.values[a_outer]) == 3
    a_new = finish(owner.prepare_node("a", [rule("a", 40)]))
    second = finish(owner.generation({"a": a_new}))
    assert owner.selected == {"a": a_old, "b": b_old}
    owner.publish(second)
    assert owner.selected == {"a": a_new, "b": b_old}
    maps.update(owner.objects["a"].maps["generation_readers"], a_old, struct.pack("=Q", 1))
    retirement = owner.reclaim(first)
    next(retirement)
    assert a_fd not in closed
    maps.update(owner.objects["a"].maps["generation_readers"], a_old, bytes(8))
    finish(retirement)
    assert a_fd in {bank.fd for bank in owner.free_banks["a"]}
    assert ("b", b_old) in owner.tables
    assert maps.touched.isdisjoint(b_maps)
    # More updates than the kernel generation maps' 128 slots: reclamation
    # keeps retained material proportional to live generations, not run length.
    for label in range(100, 240):
        version = finish(owner.prepare_node("a", [rule("a", label)]))
        generation = finish(owner.generation({"a": version}))
        previous = owner.publish(generation)
        finish(owner.reclaim(previous))
        assert not owner.generations and not owner.retired
        assert maps.touched.isdisjoint(b_maps)
        assert len(owner.tables) == 2
    assert len(owner.banks["a"]) == 3
    assert a_outer not in maps.touched
    # Withdraw, keep absent across a second publication, then reinstall.
    key = bytes.fromhex(rule("a", 7)["parameters"]["key_hex_le"])
    for present in (False, False, True):
        instruction = rule("a", 8)
        if not present:
            instruction["parameters"]["kind"] = "withdraw"
        version = finish(owner.prepare_node("a", [instruction]))
        batch = finish(owner.generation({"a": version}))
        old = owner.publish(batch)
        assert (key in maps.values[owner.tables["a", version].fd]) == present
        finish(owner.reclaim(old))
        assert maps.touched.isdisjoint(b_maps)
    # Two lookahead versions can occupy the other banks. A later writer
    # yields until the displaced active bank has no pinned readers.
    lookahead = [finish(owner.prepare_node("a", [rule("a", label)])) for label in (60, 61)]
    waiting = owner.prepare_node("a", [rule("a", 62)])
    next(waiting)
    assert not owner.free_banks["a"]
    previous = owner.publish(finish(owner.generation({"a": lookahead[0]})))
    finish(owner.reclaim(previous))
    fourth = finish(waiting)
    assert fourth > lookahead[-1] and a_outer not in maps.touched
    remaining = {bank.fd for group in owner.banks.values() for bank in group}
    owner.close()
    assert remaining <= set(closed)
