"""A failed rule removal must not abandon other independently owned resources."""
import errno
import os
from unittest.mock import Mock

import pytest

from skyseed.runner.instruction_executor import InstructionExecutor, _resource


@pytest.mark.parametrize("code", [errno.ESRCH, errno.EIO])
def test_failed_policy_removal_still_removes_interfaces_and_closes_namespace(code):
    calls = []
    class Channel:
        def local_output_rule(self, *args, **kwargs):
            calls.append("rule")
            raise OSError(code, "injected cleanup failure")
        def delete_group(self, group):
            calls.append("group")
        def delete_link(self, index):
            calls.append("identity")
        def close(self):
            calls.append("socket")
    namespace = os.open("/proc/self/ns/net", os.O_RDONLY)
    network = InstructionExecutor("linux")
    network.nodes["a"] = {"socket": Channel(), "injection": {"198.18.0.0/16"},
                          "identity_index": 10, "namespace": namespace}
    if code == errno.EIO:
        with pytest.raises(ExceptionGroup, match="cleanup failed"):
            network.close()
    else:
        network.close()
    assert calls == ["rule", "group", "identity", "socket"]
    with pytest.raises(OSError):
        os.fstat(namespace)


def test_withdrawal_group_collision_preserves_unrelated_interfaces(monkeypatch):
    network = InstructionExecutor("linux")
    network.group = 10
    network.labels = Mock()
    channel = Mock()
    tags = {2: 10, 3: 10, 4: 10, 5: 11}
    channel.set_group.side_effect = tags.__setitem__
    channel.group_members.side_effect = lambda group: {i for i, tag in tags.items() if tag == group}
    # First candidate is the helper's cleanup group, second belongs to a
    # foreign interface, and the third is free.
    choices = iter([9, 10, 11])
    monkeypatch.setattr("skyseed.runner.instruction_executor.secrets.randbelow", lambda _: next(choices))
    network.nodes["gs"] = {"socket": channel, "interfaces": {"b": 2, "c": 3, "keep": 4}}
    requests = []
    for index, peer in [(2, "b"), (3, "c")]:
        network.nodes[peer] = {"interfaces": {"gs": 7}}
        endpoints = [{"node_id": "gs", "interface": peer, "port": index},
                     {"node_id": peer, "interface": "gs", "port": 1}]
        link = {"link_id": ["gs", peer], "endpoints": endpoints}
        key = _resource(link)
        network.links[key] = link
        requests.append([{"opcode": "link.unbind", "node_id": None, "parameters": {"resource": key}},
                         {"opcode": "veth.delete", "node_id": None, "parameters": link}])
    network.withdraw_together("gs", requests)
    channel.delete_group.assert_called_once_with(12)
    assert tags == {2: 12, 3: 12, 4: 10, 5: 11}
    assert network.nodes["gs"]["interfaces"] == {"keep": 4}
    assert network.labels.unbind.call_count == 4
    assert not network.links
    network.workers.shutdown()
