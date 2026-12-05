"""Satellite agent: per-UT state, signed permits, probes, draining."""

from __future__ import annotations

import pytest

from skyseed.ut import protocol, signing
from skyseed.ut.agents.sat_agent import SatelliteAgent

KEY = "zone-a-key"
SERVICE = "10.64.1.10"
CONFIG = {
    "sat_id": "s2",
    "label": 1001,
    "control_port": 9102,
    "gs_control": ["10.2.0.254", 9100],
    "ut_control_port": 9101,
    "grace_seconds": 1,
    "key": KEY,
    "access": {"access1": "172.31.0.0/24", "access2": "172.31.1.0/24"},
    "addresses": {"access1": "172.31.0.254", "access2": "172.31.1.254"},
    "cancelled_ttl": 120,
}


class FakeClock:
    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value


class FakeTimers:
    def __init__(self, clock):
        self.clock = clock
        self.items = []

    def call_at(self, when, action):
        self.items.append((when, action))

    def call_later(self, delay, action):
        self.call_at(self.clock.value + delay, action)

    def next_delay(self, default=0.5):
        return default

    def run_due(self):
        due = sorted((item for item in self.items if item[0] <= self.clock.value),
                     key=lambda x: x[0])
        self.items = [item for item in self.items if item[0] > self.clock.value]
        for _when, action in due:
            action()


class FakeTransport:
    def __init__(self, ack=True):
        self.sent = []
        self.ack = ack

    def send(self, message, address):
        self.sent.append((message, address))
        return True

    def receive(self, timeout=None):
        if not self.ack:
            return None
        probes = [m for m, _a in self.sent if m["type"] == protocol.PROBE]
        if not probes:
            return None
        return (protocol.build(protocol.PROBE_ACK, "probe", {},
                               handover=probes[-1]["handover"]),
                tuple(CONFIG["gs_control"]))

    def types(self):
        return [m["type"] for m, _a in self.sent]


@pytest.fixture
def sat():
    clock = FakeClock()
    timers = FakeTimers(clock)
    transport = FakeTransport()
    commands = []
    logs = []
    traffic = {"bytes": 0}

    agent = SatelliteAgent(
        CONFIG, transport, timers,
        runner=commands.append,
        prober=lambda iface, address: True,
        traffic=lambda iface: traffic["bytes"],
        clock=clock, log=logs.append,
    )
    agent.transport = transport
    agent.commands = commands
    agent.logs = logs
    agent.clock = clock
    agent.timers = timers
    agent.traffic = traffic
    return agent


def prepare_message(handover="h-1", activate_at=1003.0, ut="ut1",
                    address="172.31.1.2", sign=True):
    signature = (signing.sign(KEY, handover, SERVICE, activate_at)
                 if sign else "0" * 64)
    return protocol.build(protocol.PREPARE, ut, {
        "session": "s-1", "target_sat": "s2", "ut_access_address": address,
        "service_address": SERVICE,
        "permit": {"gs_sig": signature, "activate_at": activate_at,
                   "expires": activate_at + 10},
    }, handover=handover)


def drain_message(handover="h-1", activate_at=1003.0, ut="ut1", sign=True):
    signature = (signing.sign(KEY, handover, SERVICE, activate_at)
                 if sign else "0" * 64)
    return protocol.build(protocol.DRAIN_NOTICE, ut, {
        "service_address": SERVICE, "activate_at": activate_at,
        "grace_seconds": 1, "gs_sig": signature,
    }, handover=handover)


def cancel_message(handover="h-1", activate_at=1003.0, ut="ut1"):
    return protocol.build(protocol.DRAIN_CANCEL, ut, {
        "service_address": SERVICE, "activate_at": activate_at,
        "gs_sig": signing.sign(KEY, handover, SERVICE, activate_at),
    }, handover=handover)


def make_serving(sat, ut="ut1", handover="h-1"):
    """Bring a unit to SERVING: prepare, then let T pass."""
    sat.on_prepare(prepare_message(handover=handover, ut=ut))
    sat.clock.value = 1003.5
    sat.timers.run_due()


# ---------------------------------------------------------------------- prepare
class FailingTransport(FakeTransport):
    def send(self, message, address):
        self.sent.append((message, address))
        return False


def test_prepared_send_failure_is_logged():
    """A lost PREPARED is critical: the UT would wait until F2 otherwise."""
    clock = FakeClock()
    timers = FakeTimers(clock)
    transport = FailingTransport()
    logs = []
    agent = SatelliteAgent(CONFIG, transport, timers, runner=lambda command: None,
                           prober=lambda iface, address: True,
                           traffic=lambda iface: 0, clock=clock, log=logs.append)
    agent.on_prepare(prepare_message())
    assert any("send_failed" in line for line in logs)


def test_prepare_installs_exactly_one_mpls_route(sat):
    sat.on_prepare(prepare_message())
    assert sat.commands == [
        "ip -f mpls route replace 1001 via inet 172.31.1.2 dev access2"]
    assert sat.units["ut1"]["state"] == "PREPARED_WAIT_T"


def test_prepared_is_sent_to_both_ut_and_gs(sat):
    sat.on_prepare(prepare_message())
    prepared = [(m, a) for m, a in sat.transport.sent if m["type"] == protocol.PREPARED]
    assert len(prepared) == 2
    assert prepared[0][1] == ("172.31.1.2", 9101)      # UT, over the new link
    assert prepared[1][1] == ("10.2.0.254", 9100)      # GS copy
    assert prepared[0][0]["payload"]["ok"] is True


def test_prepared_carries_the_activation_instant(sat):
    """The UT schedules its switch from this field; omitting it is a black hole."""
    sat.on_prepare(prepare_message())
    prepared = [m for m, _a in sat.transport.sent if m["type"] == protocol.PREPARED][0]
    assert prepared["payload"]["activate_at"] == pytest.approx(1003.0)
    assert prepared["payload"]["access_address"] == "172.31.1.254"


def test_bad_signature_is_rejected_before_touching_the_data_plane(sat):
    sat.on_prepare(prepare_message(sign=False))
    assert sat.commands == []
    reply = [m for m, _a in sat.transport.sent if m["type"] == protocol.PREPARED][0]
    assert reply["payload"]["reason"] == "signature_invalid"


def test_address_outside_the_access_networks_is_rejected(sat):
    sat.on_prepare(prepare_message(address="192.168.5.5"))
    assert sat.commands == []
    reply = [m for m, _a in sat.transport.sent if m["type"] == protocol.PREPARED][0]
    assert reply["payload"]["reason"] == "address_not_local"


def test_failed_ut_probe_removes_the_route(sat):
    sat._probe_ut = lambda iface, address: False
    sat.on_prepare(prepare_message())
    assert sat.commands[-1] == "ip -f mpls route del 1001"
    reply = [m for m, _a in sat.transport.sent if m["type"] == protocol.PREPARED][0]
    assert reply["payload"]["ok"] is False


def test_activation_happens_at_t(sat):
    sat.on_prepare(prepare_message())
    assert sat.units["ut1"]["state"] == "PREPARED_WAIT_T"
    sat.clock.value = 1002.9
    sat.timers.run_due()
    assert sat.units["ut1"]["state"] == "PREPARED_WAIT_T"
    sat.clock.value = 1003.1
    sat.timers.run_due()
    assert sat.units["ut1"]["role"] == "serving"


# ------------------------------------------------------------------------ drain
def test_drain_removes_delivery_after_grace_when_idle(sat):
    make_serving(sat)
    sat.on_drain_notice(drain_message())
    assert sat.units["ut1"]["state"] == "DRAINING"

    sat.clock.value = 1003.9          # before T+grace
    sat.timers.run_due()
    assert sat.units["ut1"]["state"] == "DRAINING"

    sat.clock.value = 1004.1
    sat.timers.run_due()
    assert sat.commands[-1] == "ip -f mpls route del 1001"
    assert sat.units["ut1"]["state"] == "RELEASED"


def test_traffic_still_flowing_keeps_the_delivery(sat):
    make_serving(sat)
    sat.traffic["bytes"] = 500
    sat.on_drain_notice(drain_message())
    sat.traffic["bytes"] = 900        # the label never moved
    sat.clock.value = 1004.1
    sat.timers.run_due()

    assert "ip -f mpls route del 1001" not in sat.commands
    assert any("drain_kept_traffic_present" in line for line in sat.logs)
    assert sat.units["ut1"]["state"] == "SERVING"


def test_cancel_before_t_returns_to_serving_and_stales_the_timer(sat):
    make_serving(sat)
    sat.on_drain_notice(drain_message())
    sat.on_drain_cancel(cancel_message())
    assert sat.units["ut1"]["state"] == "SERVING"

    sat.clock.value = 1005.0
    sat.timers.run_due()
    # The stale timer must not remove the delivery.
    assert sat.units["ut1"]["state"] == "SERVING"
    assert sat.commands == ["ip -f mpls route replace 1001 via inet 172.31.1.2 dev access2"]


def test_cancel_arriving_before_notice_makes_it_ignored(sat):
    make_serving(sat)
    sat.on_drain_cancel(cancel_message())
    sat.on_drain_notice(drain_message())

    assert sat.units["ut1"]["state"] == "SERVING"
    assert any("drain_ignored" in line for line in sat.logs)


def test_drain_with_bad_signature_is_ignored(sat):
    make_serving(sat)
    sat.on_drain_notice(drain_message(sign=False))
    assert sat.units["ut1"]["state"] == "SERVING"
    assert any("drain_rejected" in line for line in sat.logs)


# -------------------------------------------------------------------- per-UT
def test_two_units_keep_independent_state(sat):
    sat.on_prepare(prepare_message(ut="ut1", handover="h-1", address="172.31.1.2"))
    sat.on_prepare(prepare_message(ut="ut2", handover="h-2", address="172.31.0.2"))

    assert sat.units["ut1"]["state"] == "PREPARED_WAIT_T"
    assert sat.units["ut2"]["state"] == "PREPARED_WAIT_T"
    assert sat.units["ut1"]["iface"] == "access2"
    assert sat.units["ut2"]["iface"] == "access1"

    sat.on_drain_cancel(cancel_message(ut="ut1", handover="h-1"))
    # Cancelling one UT must not disturb the other.
    assert sat.units["ut2"]["state"] == "PREPARED_WAIT_T"
