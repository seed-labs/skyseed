"""UT agent state machine, exercised without containers."""

from __future__ import annotations

import time

import pytest

from skyseed.ut import protocol
from skyseed.ut.agents.ut_client import UTAgent

CONFIG = {
    "ut_id": "ut1",
    "zone": "zone-a",
    "default_satellite": "s1",
    "gs_control": ["10.2.0.254", 9100],
    "control_port": 9101,
    "links": {
        "s1": {"iface": "access1", "address": "172.31.0.2", "gateway": "172.31.0.254"},
        "s2": {"iface": "access2", "address": "172.31.1.2", "gateway": "172.31.1.254"},
    },
}


class FakeTransport:
    def __init__(self):
        self.sent = []

    def send(self, message, address):
        self.sent.append((message, address))
        return True


@pytest.fixture
def agent():
    transport = FakeTransport()
    commands = []
    scheduled = []

    def runner(command):
        commands.append(command)

    def schedule(delay, action):
        scheduled.append((delay, action))

    instance = UTAgent(CONFIG, transport, runner=runner, schedule=schedule,
                       log=lambda _line: None)
    instance.commands = commands
    instance.scheduled = scheduled
    instance.transport = transport
    return instance


def switches(agent):
    """Scheduled actions that perform the switch (not the F2 prepare timeout)."""
    return [entry for entry in agent.scheduled
            if getattr(entry[1], "__name__", "") == "switch"]


def register_and_attach(agent):
    agent.register()
    agent.on_offer(
        protocol.build(protocol.OFFER, "ut1",
                       {"session": "s-1", "service_address": "10.64.1.10",
                        "lease_seconds": 60, "sat": "s1"},
                       attempt=1),
        ("10.2.0.254", 9100),
    )
    agent.on_ready(
        protocol.build(protocol.READY, "ut1",
                       {"session": "s-1", "lease_expiry": time.time() + 60, "sat": "s1"},
                       attempt=1),
        ("10.2.0.254", 9100),
    )


def test_register_goes_to_the_gs_control_address(agent):
    agent.register()
    assert agent.state == "WAIT_OFFER"
    message, address = agent.transport.sent[-1]
    assert message["type"] == protocol.REGISTER
    assert address == ("10.2.0.254", 9100)
    assert message["payload"]["zone"] == "zone-a"


def test_offer_stores_candidates(agent):
    agent.on_offer(
        protocol.build(protocol.OFFER, "ut1",
                       {"session": "s-1", "service_address": "10.64.1.10",
                        "candidates": ["gs-a", "gs-b", "gs-c"]}, attempt=1),
        ("10.2.0.254", 9100))
    assert agent.candidates == ["gs-a", "gs-b", "gs-c"]


def test_offer_configures_the_service_address_and_confirms(agent):
    agent.register()
    agent.on_offer(
        protocol.build(protocol.OFFER, "ut1",
                       {"session": "s-1", "service_address": "10.64.1.10"}, attempt=1),
        ("10.2.0.254", 9100),
    )
    assert agent.service_address == "10.64.1.10"
    assert agent.state == "WAIT_READY"
    assert any("10.64.1.10/32" in command for command in agent.commands)
    assert agent.transport.sent[-1][0]["type"] == protocol.CONFIRM


def test_ready_moves_to_attached(agent):
    register_and_attach(agent)
    assert agent.state == "ATTACHED"
    assert agent.serving == "s1"


def test_handover_carries_the_target_link_address(agent):
    register_and_attach(agent)
    agent.request_handover("s2")
    message, address = agent.transport.sent[-1]
    assert message["type"] == protocol.PREPARE
    assert message["payload"]["ut_access_address"] == "172.31.1.2"
    assert message["payload"]["session"] == "s-1"
    assert agent.state == "PREPARING"
    assert address == ("10.2.0.254", 9100)


def test_handover_rejected_when_not_attached(agent):
    agent.request_handover("s2")
    assert agent.state == "IDLE"
    assert not agent.transport.sent


def test_prepared_ok_schedules_and_applies_the_switch(agent):
    register_and_attach(agent)
    agent.request_handover("s2")
    agent.on_prepared(
        protocol.build(protocol.PREPARED, "ut1",
                       {"sat": "s2", "ok": True, "activate_at": time.time() + 0.01},
                       handover=agent.handover),
        ("172.31.1.2", 9102),
    )
    assert agent.state == "READY_TO_SWITCH"
    pending = switches(agent)
    assert len(pending) == 1

    _delay, action = pending[0]
    action()

    assert agent.state == "ATTACHED"
    assert agent.serving == "s2"
    assert any("172.31.1.254" in command and "access2" in command
               for command in agent.commands)


def test_prepared_failure_keeps_the_old_satellite(agent):
    register_and_attach(agent)
    agent.request_handover("s2")
    agent.on_prepared(
        protocol.build(protocol.PREPARED, "ut1",
                       {"sat": "s2", "ok": False, "reason": "probe_failed"},
                       handover=agent.handover),
        ("172.31.1.2", 9102),
    )
    assert agent.state == "ATTACHED"
    assert agent.serving == "s1"
    assert not switches(agent)
    assert not any("172.31.1.254" in command for command in agent.commands)


def test_prepared_for_another_handover_is_ignored(agent):
    register_and_attach(agent)
    agent.request_handover("s2")
    agent.on_prepared(
        protocol.build(protocol.PREPARED, "ut1",
                       {"sat": "s2", "ok": True, "activate_at": time.time()},
                       handover="h-someone-else"),
        ("172.31.1.2", 9102),
    )
    assert agent.state == "PREPARING"
    assert not switches(agent)


def test_prepare_times_out_and_stays_on_the_old_satellite(agent):
    """F2: no usable PREPARED -> back to ATTACHED (never stuck in PREPARING)."""
    register_and_attach(agent)
    agent.request_handover("s2")
    assert agent.state == "PREPARING"

    timeout = [action for delay, action in agent.scheduled if delay > 0][-1]
    timeout()

    assert agent.state == "ATTACHED"
    assert agent.serving == "s1"
    assert not any("172.31.1.254" in command for command in agent.commands)


def test_stale_prepare_timer_does_not_abort_a_newer_handover(agent):
    register_and_attach(agent)
    agent.request_handover("s2")
    stale = [action for delay, action in agent.scheduled if delay > 0][-1]

    agent.state = "ATTACHED"               # pretend the first one failed
    agent.request_handover("s2")           # a new handover is now in flight
    stale()                                # the old timer fires

    assert agent.state == "PREPARING"      # untouched


def test_plan_file_can_inject_a_bad_address(agent, tmp_path):
    plan = tmp_path / "handover_target"
    agent.config = dict(CONFIG, plan_file=str(plan))
    register_and_attach(agent)
    plan.write_text("s2:badaddr\n", encoding="utf-8")
    agent.tick(now=time.time() + 100)

    message, _address = agent.transport.sent[-1]
    assert message["payload"]["ut_access_address"] == "192.168.5.5"
    assert agent.state == "PREPARING"


def test_plan_file_can_inject_a_bad_session(agent, tmp_path):
    plan = tmp_path / "handover_target"
    agent.config = dict(CONFIG, plan_file=str(plan))
    register_and_attach(agent)
    plan.write_text("s2:badsession\n", encoding="utf-8")
    agent.tick(now=time.time() + 100)

    message, _address = agent.transport.sent[-1]
    assert message["payload"]["session"] == "invalid-session"


def test_lease_is_renewed_at_half_its_lifetime(agent):
    """Without renewal the session expires and the next PREPARE looks broken."""
    register_and_attach(agent)
    sent_before = len(agent.transport.sent)

    agent.tick(now=time.time() + 1)          # too early
    assert len(agent.transport.sent) == sent_before

    agent.tick(now=time.time() + 45)         # past half of the 60 s lease
    renewals = [m for m, _a in agent.transport.sent[sent_before:]
                if m["type"] == protocol.CONFIRM]
    assert len(renewals) == 1
    assert renewals[0]["attempt"] >= 2       # a new attempt, so the GS re-evaluates


ASSIGNMENT_CONFIG = dict(
    CONFIG,
    zone_point={"lat": 0.0, "lon": 0.0},
    orbits={
        # Two equatorial satellites half a period apart: at t=0 s1 is overhead,
        # at half a period s2 is.  No script involved.
        "s1": {"altitude_km": 1200.0, "inclination_deg": 0.0, "period_s": 200.0,
               "phase0_deg": 0.0, "raan_deg": 0.0},
        "s2": {"altitude_km": 1200.0, "inclination_deg": 0.0, "period_s": 200.0,
               "phase0_deg": 180.0, "raan_deg": 0.0},
    },
    assignment={"min_elevation_deg": 5.0, "hysteresis_deg": 2.0, "interval_s": 1.0},
)


def assignment_agent():
    transport = FakeTransport()
    commands, scheduled = [], []
    instance = UTAgent(ASSIGNMENT_CONFIG, transport, runner=commands.append,
                       schedule=lambda delay, action: scheduled.append((delay, action)),
                       log=lambda _line: None)
    instance.commands = commands
    instance.scheduled = scheduled
    return instance


def test_assignment_keeps_the_current_satellite_while_it_is_best():
    agent = assignment_agent()
    register_and_attach(agent)
    assert agent.serving == "s1"

    agent.tick(now=2.0)                     # s1 still overhead

    assert agent.state == "ATTACHED"
    assert not [m for m, _a in agent.transport.sent if m["type"] == protocol.PREPARE]


def test_assignment_drives_a_handover_when_the_orbit_moves():
    """Seam ① end to end: elevation changes, a PREPARE appears, protocol unchanged."""
    agent = assignment_agent()
    register_and_attach(agent)

    agent.tick(now=100.0)                   # half a period: s2 is overhead now

    assert agent.state == "PREPARING"
    message, _address = agent.transport.sent[-1]
    assert message["type"] == protocol.PREPARE
    assert message["payload"]["target_sat"] == "s2"


def test_assignment_does_not_hand_over_below_the_mask():
    agent = assignment_agent()
    register_and_attach(agent)

    # 3/4 of a period: neither satellite is above the 5 degree mask.
    agent.tick(now=150.0)

    assert agent.state == "ATTACHED"
    assert not [m for m, _a in agent.transport.sent if m["type"] == protocol.PREPARE]


def test_no_service_is_logged_once_per_gap_not_every_interval():
    """An uncovered window lasts tens of seconds; one line is enough."""
    logs = []
    agent = UTAgent(ASSIGNMENT_CONFIG, FakeTransport(),
                    runner=lambda command: None,
                    schedule=lambda delay, action: None,
                    log=logs.append)
    register_and_attach(agent)
    logs.clear()

    for moment in (150.0, 153.0, 156.0):        # all inside the gap
        agent.tick(now=moment)

    assert sum(1 for line in logs if "no_service" in line) == 1


def test_plan_file_triggers_a_handover(agent, tmp_path):
    plan = tmp_path / "handover_target"
    agent.config = dict(CONFIG, plan_file=str(plan))
    register_and_attach(agent)

    plan.write_text("s2\n", encoding="utf-8")
    agent.tick(now=time.time() + 100)

    assert agent.state == "PREPARING"
    message, _address = agent.transport.sent[-1]
    assert message["type"] == protocol.PREPARE
    assert message["payload"]["target_sat"] == "s2"
    assert not plan.exists()          # consumed, not replayed


def test_plan_file_is_ignored_when_not_attached(agent, tmp_path):
    plan = tmp_path / "handover_target"
    agent.config = dict(CONFIG, plan_file=str(plan))
    plan.write_text("s2\n", encoding="utf-8")

    agent.tick(now=time.time() + 100)

    assert agent.state == "IDLE"
    assert not plan.exists()


def test_register_retries_until_the_gs_is_up(agent):
    """The GS may start ~25 s after the UT; retries must cover that gap."""
    agent.register()
    first = len(agent.transport.sent)

    agent.tick(now=time.time() + 0.1)          # too early
    assert len(agent.transport.sent) == first

    later = time.time() + 10.0
    agent.tick(now=later)                      # past retry_interval
    assert len(agent.transport.sent) == first + 1

    resent = agent.transport.sent[-1][0]
    assert resent["type"] == protocol.REGISTER
    assert resent["attempt"] == 1              # same attempt -> idempotent


def test_missing_activate_at_returns_to_attached(agent):
    """Aligned with the GS: an unusable permit means "stay on the old satellite".

    Switching here would create the reverse black hole (UT on the new
    satellite, GS label still on the old one).
    """
    register_and_attach(agent)
    agent.request_handover("s2")
    agent.on_prepared(
        protocol.build(protocol.PREPARED, "ut1", {"sat": "s2", "ok": True},
                       handover=agent.handover),
        ("172.31.1.2", 9102),
    )
    assert agent.state == "ATTACHED"
    assert agent.serving == "s1"
    assert not switches(agent)
    assert not any("172.31.1.254" in command for command in agent.commands)


def test_late_activate_switches_immediately_and_records_it():
    """A permit whose T already passed must not be ignored.

    Ignoring it would leave the UT on the old satellite while the GS has
    already moved its label to the new one — a downlink black hole.
    """
    logs = []
    commands, scheduled = [], []
    agent = UTAgent(
        CONFIG, FakeTransport(),
        runner=commands.append,
        schedule=lambda delay, action: scheduled.append((delay, action)),
        log=logs.append,
    )
    register_and_attach(agent)
    agent.request_handover("s2")
    agent.on_prepared(
        protocol.build(protocol.PREPARED, "ut1",
                       {"sat": "s2", "ok": True, "activate_at": time.time() - 5},
                       handover=agent.handover),
        ("172.31.1.2", 9102),
    )

    assert agent.state == "ATTACHED"
    assert agent.serving == "s2"
    assert not [x for x in scheduled if getattr(x[1], "__name__", "") == "switch"]
    assert any("late_activate" in line for line in logs)
    assert any("172.31.1.254" in command and "access2" in command
               for command in commands)
