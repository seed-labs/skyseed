"""GS service: permits, the T-200ms decision and the label switch."""

from __future__ import annotations

import pytest

from skyseed.ut import protocol, signing
from skyseed.ut.agents.gs_service import GSService

KEY = "zone-a-key"
SERVICE = "10.64.1.10"
CONFIG = {
    "initial_satellite": "s1",
    "control_port": 9100,
    "backbone_iface": "backbone",
    "lease_seconds": 60,
    "grace_seconds": 1,
    "handover_lead": 3.0,
    "decision_margin": 0.2,
    "key": KEY,
    "service_addresses": {"ut1": "10.64.1.10"},
    "satellites": {
        "s1": {"backbone": "10.2.0.11", "label": 1000, "control": ["10.2.0.11", 9102]},
        "s2": {"backbone": "10.2.0.12", "label": 1001, "control": ["10.2.0.12", 9102]},
    },
}


class FakeClock:
    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value


class FakeTimers:
    """Collect absolute timers; tests move the clock and fire what is due."""

    def __init__(self):
        self.items = []

    def call_at(self, when, action):
        self.items.append((when, action))

    def call_later(self, delay, action):
        self.call_at(0.0, action)

    def next_delay(self, default=0.5):
        return default

    def run_due(self):
        now = self.now
        due = sorted((item for item in self.items if item[0] <= now), key=lambda x: x[0])
        self.items = [item for item in self.items if item[0] > now]
        for _when, action in due:
            action()

    def soonest(self):
        return min((when for when, _action in self.items), default=None)


class FakeTransport:
    def __init__(self):
        self.sent = []

    def send(self, message, address):
        self.sent.append((message, address))
        return True


@pytest.fixture
def gs():
    clock = FakeClock()
    timers = FakeTimers()
    timers.now = clock.value
    transport = FakeTransport()
    commands = []
    logs = []
    service = GSService(CONFIG, transport, timers, runner=commands.append,
                        clock=clock, log=logs.append)
    service.transport = transport
    service.commands = commands
    service.logs = logs
    service.clock = clock
    service.timers = timers
    return service


def register(gs):
    return gs.on_register(
        protocol.build(protocol.REGISTER, "ut1",
                       {"zone": "zone-a", "access_address": "172.31.0.2"}, attempt=1))


def prepare(gs, handover="h-1"):
    return gs.on_prepare(
        protocol.build(protocol.PREPARE, "ut1",
                       {"session": gs.sessions["ut1"]["session"], "target_sat": "s2",
                        "ut_access_address": "172.31.1.2"},
                       attempt=1, handover=handover))


def prepared(gs, ok, handover="h-1", activate_at=None):
    entry = gs.handovers.get(handover) or {}
    moment = entry.get("activate_at", 0.0) if activate_at is None else activate_at
    return gs.on_prepared(
        protocol.build(protocol.PREPARED, "ut1",
                       {"sat": "s2", "ok": ok, "activate_at": moment},
                       handover=handover))


def test_register_hands_out_session_and_label(gs):
    offer = register(gs)
    assert offer["type"] == protocol.OFFER
    assert offer["payload"]["service_address"] == "10.64.1.10"
    assert offer["payload"]["label_down"] == 1000
    assert gs.sessions["ut1"]["serving"] == "s1"


def test_offer_carries_candidates_only_when_configured(gs):
    plain = register(gs)
    assert "candidates" not in plain["payload"]
    gs.config["candidates"] = {"ut1": ["gs-a", "gs-b", "gs-c"]}
    offer = register(gs)
    assert offer["payload"]["candidates"] == ["gs-a", "gs-b", "gs-c"]


def test_confirm_returns_ready(gs):
    register(gs)
    ready = gs.on_confirm(
        protocol.build(protocol.CONFIRM, "ut1",
                       {"session": gs.sessions["ut1"]["session"],
                        "service_address": "10.64.1.10"}, attempt=1))
    assert ready["type"] == protocol.READY


def test_prepare_notifies_old_satellite_and_forwards_with_permit(gs):
    register(gs)
    prepare(gs)

    drain = [m for m, a in gs.transport.sent if m["type"] == protocol.DRAIN_NOTICE]
    forwarded = [m for m, a in gs.transport.sent if m["type"] == protocol.PREPARE]
    assert len(drain) == 1 and len(forwarded) == 1

    # DRAIN_NOTICE goes to the old satellite, PREPARE to the new one.
    assert gs.transport.sent[0][1] == ("10.2.0.11", 9102)
    assert gs.transport.sent[1][1] == ("10.2.0.12", 9102)

    permit = forwarded[0]["payload"]["permit"]
    activate_at = permit["activate_at"]
    assert signing.verify(KEY, "h-1", "10.64.1.10", activate_at, permit["gs_sig"])
    assert permit["expires"] > activate_at


def test_decision_timer_is_margin_before_t(gs):
    register(gs)
    prepare(gs)
    entry = gs.handovers["h-1"]
    assert gs.timers.soonest() == pytest.approx(entry["activate_at"] - 0.2)


def test_commit_switches_the_label(gs):
    register(gs)
    prepare(gs)
    prepared(gs, ok=True)

    entry = gs.handovers["h-1"]
    gs.clock.value = entry["activate_at"] - 0.1
    gs.timers.now = gs.clock.value
    gs.timers.run_due()

    gs.clock.value = entry["activate_at"] + 0.1
    gs.timers.now = gs.clock.value
    gs.timers.run_due()

    assert any("encap mpls 1001" in command for command in gs.commands)
    assert gs.sessions["ut1"]["serving"] == "s2"


def test_prepared_failure_cancels_the_drain(gs):
    register(gs)
    prepare(gs)
    prepared(gs, ok=False)

    entry = gs.handovers["h-1"]
    gs.clock.value = entry["activate_at"]
    gs.timers.now = gs.clock.value
    gs.timers.run_due()

    cancels = [m for m, a in gs.transport.sent if m["type"] == protocol.DRAIN_CANCEL]
    assert len(cancels) == 1
    assert cancels[0]["payload"]["gs_sig"]
    assert gs.transport.sent[-1][1] == ("10.2.0.11", 9102)
    assert not gs.commands
    assert gs.sessions["ut1"]["serving"] == "s1"


def test_missing_prepared_cancels_too(gs):
    register(gs)
    prepare(gs)

    entry = gs.handovers["h-1"]
    gs.clock.value = entry["activate_at"]
    gs.timers.now = gs.clock.value
    gs.timers.run_due()

    assert any(m["type"] == protocol.DRAIN_CANCEL for m, _a in gs.transport.sent)
    assert not gs.commands


def test_late_prepared_does_not_flip_the_decision(gs):
    register(gs)
    prepare(gs)
    entry = gs.handovers["h-1"]

    gs.clock.value = entry["activate_at"]
    gs.timers.now = gs.clock.value
    gs.timers.run_due()          # cancelled: nothing had arrived

    prepared(gs, ok=True)        # arrives after the decision
    assert gs.handovers["h-1"]["prepared_late"] is True
    assert any("prepared_late" in line for line in gs.logs)
    assert not gs.commands


def test_probe_is_answered_with_ack(gs):
    """The satellite's label-path probe must get a matching ACK."""
    reply = gs.on_probe(protocol.build(protocol.PROBE, "probe", {}, handover="h-1"))
    assert reply["type"] == protocol.PROBE_ACK
    assert reply["handover"] == "h-1"


def test_prepared_without_activation_instant_is_treated_as_failure(gs):
    """A satellite bug must not move the label: the UT applies the same rule."""
    register(gs)
    prepare(gs)
    entry = gs.handovers["h-1"]
    gs.on_prepared(protocol.build(
        protocol.PREPARED, "ut1", {"sat": "s2", "ok": True}, handover="h-1"))

    assert gs.handovers["h-1"]["prepared_ok"] is False

    gs.clock.value = entry["activate_at"]
    gs.timers.now = gs.clock.value
    gs.timers.run_due()

    assert any(m["type"] == protocol.DRAIN_CANCEL for m, _a in gs.transport.sent)
    assert not gs.commands


def test_prepared_with_a_different_instant_is_treated_as_failure(gs):
    register(gs)
    prepare(gs)
    entry = gs.handovers["h-1"]
    prepared(gs, ok=True, activate_at=entry["activate_at"] + 5)
    assert gs.handovers["h-1"]["prepared_ok"] is False


def test_renewal_extends_the_lease_and_a_later_prepare_still_works(gs):
    """CONFIRM doubles as renewal; PREPARE must see the *new* expiry.

    If on_prepare read the expiry captured at OFFER time, every handover after
    ~60 s would fail while looking like a handover bug.
    """
    register(gs)
    assert gs.sessions["ut1"]["lease_expiry"] == pytest.approx(1060.0)

    gs.clock.value = 1029.9                       # 29.9 s in: renewal time
    gs.timers.now = gs.clock.value
    gs.on_confirm(protocol.build(
        protocol.CONFIRM, "ut1",
        {"session": gs.sessions["ut1"]["session"], "service_address": SERVICE},
        attempt=2))

    assert gs.sessions["ut1"]["lease_expiry"] == pytest.approx(1089.9)

    reply = prepare(gs)                           # still attached, lease fresh
    assert reply is None                          # forwarded, no rejection
    assert any(m["type"] == protocol.DRAIN_NOTICE for m, _a in gs.transport.sent)


def test_prepare_after_expiry_is_rejected_without_any_drain_notice(gs):
    """The GS-side rejection path must not touch S_cur at all.

    This is the fourth injection: an expired lease is refused before any
    DRAIN_NOTICE leaves the GS, so S_cur stays SERVING and never sees a notice.
    """
    register(gs)
    gs.clock.value = 1060.5                       # past the lease, no renewal
    gs.timers.now = gs.clock.value

    reply = prepare(gs)

    assert reply["type"] == protocol.PREPARED
    assert reply["payload"]["reason"] == "lease_expired"
    assert not any(m["type"] == protocol.DRAIN_NOTICE for m, _a in gs.transport.sent)
    assert not any(m["type"] == protocol.PREPARE for m, _a in gs.transport.sent)
    assert any("lease_expired" in line for line in gs.logs)


def test_renewal_arriving_after_the_handover_attempt_does_not_help(gs):
    """Order matters: PREPARE first at an expired lease fails, then renew works."""
    register(gs)
    gs.clock.value = 1060.5
    gs.timers.now = gs.clock.value
    assert prepare(gs)["payload"]["reason"] == "lease_expired"

    gs.on_confirm(protocol.build(
        protocol.CONFIRM, "ut1",
        {"session": gs.sessions["ut1"]["session"], "service_address": SERVICE},
        attempt=3))
    assert prepare(gs) is None                    # a fresh attempt now succeeds


def test_commit_happens_without_any_complete_message(gs):
    """F3: COMPLETE is a record, not a precondition.  Its loss changes nothing."""
    register(gs)
    prepare(gs)
    prepared(gs, ok=True)

    entry = gs.handovers["h-1"]
    # decide() at T-margin schedules the commit; both must run.
    gs.clock.value = entry["activate_at"] - 0.1
    gs.timers.now = gs.clock.value
    gs.timers.run_due()
    gs.clock.value = entry["activate_at"] + 0.1
    gs.timers.now = gs.clock.value
    gs.timers.run_due()

    assert any("encap mpls 1001" in command for command in gs.commands)
    assert gs.sessions["ut1"]["serving"] == "s2"
    # No COMPLETE was ever delivered, and the switch happened anyway.
    assert not any(" complete " in line for line in gs.logs)


def test_unknown_session_is_rejected(gs):
    reply = gs.on_prepare(
        protocol.build(protocol.PREPARE, "ut1",
                       {"session": "s-nope", "target_sat": "s2",
                        "ut_access_address": "172.31.1.2"}, handover="h-9"))
    assert reply["type"] == protocol.PREPARED
    assert reply["payload"]["ok"] is False
    assert reply["payload"]["reason"] == "unknown_session"
