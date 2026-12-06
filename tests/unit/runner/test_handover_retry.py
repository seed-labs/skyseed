"""A rejected attempt can be retried under the same intent id.

The plan layer treats (handover_id, attempt) as the identity: two attempts of
one intent are accepted as long as their windows do not overlap, and a rejected
first attempt must not consume or poison the second.
"""
from datetime import datetime, timedelta, timezone

from skyseed import HandoverPlan
from skyseed.pc.handover import validate_handovers
from skyseed.runner.handover_schedule import HandoverSchedule

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
KEY = "k" * 32


def plan(attempt, activate, target="sat-b"):
    return HandoverPlan.create(
        handover_id="h-1", attempt=attempt, ut_id="ut1", target_sat=target,
        prepare_at=START + timedelta(seconds=activate - 3),
        adoption_deadline=START + timedelta(seconds=activate - 0.2),
        activate_at=START + timedelta(seconds=activate),
        grace_s=2.0, key=KEY)


def at(second):
    return START + timedelta(seconds=second)


def test_two_attempts_of_one_intent_are_both_accepted():
    first, second = plan(1, 120), plan(2, 180, target="sat-a")

    accepted, rejected = validate_handovers([first, second], KEY)

    assert [item.attempt for item in accepted] == [1, 2]
    assert rejected == []


def test_a_retry_inside_the_grace_window_is_still_rejected():
    first, second = plan(1, 120), plan(2, 121)

    accepted, rejected = validate_handovers([first, second], KEY)

    assert [item.attempt for item in accepted] == [1]
    assert [reason for _, reason in rejected] == ["overlapping_handover"]


def test_rejected_first_attempt_does_not_poison_the_retry():
    first, second = plan(1, 120), plan(2, 180, target="sat-a")
    answers = {1: {"status": "rejected", "reason": "probe_ut_failed"},
               2: {"status": "adopted"}}
    schedule = HandoverSchedule([first, second], reader=lambda item: answers[item.attempt])

    triggered = schedule.advance(at(117))
    assert [(item.kind, item.attempt, item.status) for item in triggered] == [
        ("handover_prepare_triggered", 1, None), ("handover_adoption", 1, "rejected")]

    later = schedule.advance(at(177))
    assert [(item.kind, item.attempt, item.status) for item in later] == [
        ("handover_prepare_triggered", 2, None), ("handover_adoption", 2, "adopted")]

    ready = schedule.advance(at(180))
    assert [(item.kind, item.attempt) for item in ready] == [("handover_activate_ready", 2)]
    assert schedule.next_timestamp() is None
