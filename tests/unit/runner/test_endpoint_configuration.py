from unittest.mock import Mock

import pytest

from skyseed.runner.instruction_executor import InstructionExecutor


@pytest.mark.parametrize("delivery", ["together", "split", "reversed"])
def test_configured_ports_use_each_ends_plan_values(delivery):
    network = InstructionExecutor("linux")
    channels = [Mock(), Mock()]
    ends = []
    configs = []
    for i, (name, mac, mtu) in enumerate([("left", "02:01:02:03:04:05", 1408),
                                         ("right", "02:10:20:30:40:50", 1600)]):
        channel = channels[i]
        channel.link_index.return_value = i + 8
        network.nodes[name] = {"socket": channel, "namespace": i + 10, "interfaces": {}}
        ends.append({"node_id": name, "interface": "port"})
        configs.append({"opcode": "interface.configure", "node_id": name, "parameters": {
            "interface": "port", "mac": mac, "mtu": mtu, "address": f"192.0.2.{i}/31",
            "peer_address": f"192.0.2.{1-i}", "peer_mac": "02:00:00:00:01:02"}})
    create = {"opcode": "veth.create", "node_id": None, "parameters": {
        "endpoints": ends, "link_id": ["left", "right"]}}
    if delivery == "split":
        network.apply([create])
        network.apply(configs)
    else:
        network.apply([create, *(configs if delivery == "together" else reversed(configs))])
    extras = {}
    if delivery == "together":
        extras = {"mac": "02:01:02:03:04:05", "mtu": 1408,
                  "peer_mac": "02:10:20:30:40:50", "peer_mtu": 1600}
    channels[0].create_veth.assert_called_once_with("port", "port", 11, group=network.group,
                                                   peer_group=network.group, **extras)
    for i, (channel, config) in enumerate(zip(channels, configs)):
        p = config["parameters"]
        attrs = {} if delivery == "together" else {"mac": p["mac"], "mtu": p["mtu"]}
        channel.configure_endpoint.assert_called_once_with(i + 8, **attrs)
        channel.address.assert_called_once_with(i + 8, p["address"])
        channel.neighbour.assert_called_once_with(i + 8, p["peer_address"], p["peer_mac"])
    # A later change to an existing port must still reach the kernel.
    configs[0]["parameters"]["mtu"] = 1300
    network.apply([configs[0]])
    channels[0].configure_endpoint.assert_called_with(8, mac="02:01:02:03:04:05", mtu=1300)
    network.workers.shutdown()
