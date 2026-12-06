"""Control-plane relay: registration travels through the serving satellite.

A terminal has no service address before it registers, so the label path that
would carry it to the anchor does not exist yet.  Like RRC signalling in 5G NTN,
the request goes over the access link to the satellite, which forwards it to the
terminal's own anchor and hands the answer back.
"""

from __future__ import annotations

from skyseed.ut import protocol
from skyseed.ut.agents.sat_agent import SatelliteAgent

CONFIG = {
    "sat_id": "s1",
    "key": "k" * 64,
    "control_port": 9102,
    "ut_control_port": 9101,
    "gs_control": ["10.2.0.251", 9100],
    "gs_by_ut": {"ut1": ["10.2.0.252", 9100]},
    "label": 1000,
    "labels": {"ut1": 1000},
    "grace_seconds": 1,
    "cancelled_ttl": 120,
    "probe_timeout": 0.3,
    "access": {"access1": "172.31.0.0/24"},
    "addresses": {"access1": "172.31.0.254"},
}


class FakeTransport:
    def __init__(self):
        self.sent = []

    def send(self, message, address):
        self.sent.append((message, address))
        return True


class FakeTimers:
    def call_at(self, when, action):
        pass

    def call_later(self, delay, action):
        pass


def agent():
    transport = FakeTransport()
    return SatelliteAgent(CONFIG, transport, FakeTimers(), log=lambda line: None), transport


def test_register_goes_to_that_terminals_own_anchor():
    satellite, transport = agent()
    satellite.on_message(protocol.build(
        protocol.REGISTER, "ut1", {"zone": "zone-a", "access_address": "172.31.0.2"}, attempt=1))
    # ut1 anchors on gs_by_ut, not on the satellite's default GS.
    assert transport.sent[-1][1] == ("10.2.0.252", 9100)
    assert satellite.relay_targets["ut1"] == ("172.31.0.2", 9101)


def test_the_offer_returns_over_the_access_link():
    satellite, transport = agent()
    satellite.on_message(protocol.build(
        protocol.REGISTER, "ut1", {"access_address": "172.31.0.2"}, attempt=1))
    satellite.on_message(protocol.build(
        protocol.OFFER, "ut1", {"session": "s", "service_address": "192.0.2.10"}, attempt=1))
    assert transport.sent[-1][1] == ("172.31.0.2", 9101)


def test_confirm_is_relayed_too():
    satellite, transport = agent()
    satellite.on_message(protocol.build(
        protocol.CONFIRM, "ut1", {"access_address": "172.31.0.2", "session": "s"}, attempt=1))
    assert transport.sent[-1][1] == ("10.2.0.252", 9100)


def test_an_answer_for_an_unknown_terminal_is_dropped():
    satellite, transport = agent()
    before = len(transport.sent)
    satellite.on_message(protocol.build(protocol.READY, "ut9", {"session": "s"}, attempt=1))
    assert len(transport.sent) == before, "no route back must not crash or spray"
