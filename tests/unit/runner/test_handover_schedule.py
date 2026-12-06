"""Step 3: scheduling handover intents and their adoption results.

No containers and no data plane: the schedule only decides which events are
due, and the Runner records them.
"""
from datetime import datetime, timedelta, timezone

from skyseed import HandoverPlan
from skyseed.runner.handover_schedule import HandoverSchedule

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
KEY = "k" * 32


def plan(handover_id="h-1", prepare=3.0, deadline=5.8, activate=6.0, target="sat-1"):
    return HandoverPlan.create(
        handover_id=handover_id, attempt=1, ut_id="ut1", target_sat=target,
        prepare_at=START + timedelta(seconds=prepare),
        adoption_deadline=START + timedelta(seconds=deadline),
        activate_at=START + timedelta(seconds=activate),
        grace_s=2.0, key=KEY)


def kinds(events):
    return [event.kind for event in events]


def test_adopted_path_triggers_then_reports_adoption():
    item = plan()
    schedule = HandoverSchedule([item], reader=lambda plan: {"status": "adopted"})

    events = schedule.advance(item.prepare_at)

    assert kinds(events) == ["handover_prepare_triggered", "handover_adoption"]
    assert events[0].handover_id == "h-1" and events[0].target_sat == "sat-1"
    assert events[1].status == "adopted"
    # Adoption only makes the plan ready; it does not apply anything.
    assert schedule.next_timestamp() == item.activate_at


def test_adopted_plan_becomes_ready_at_activation():
    item = plan()
    schedule = HandoverSchedule([item], reader=lambda plan: {"status": "adopted"})
    schedule.advance(item.prepare_at)

    events = schedule.advance(item.activate_at)

    assert kinds(events) == ["handover_activate_ready"]
    assert events[0].handover_id == "h-1"
    # Every event is an observation; nothing in the schedule touches veths.
    assert all(event.kind.startswith("handover_") for event in events)
    assert schedule.next_timestamp() is None


def test_rejected_plan_never_becomes_ready():
    item = plan()
    schedule = HandoverSchedule(
        [item], reader=lambda plan: {"status": "rejected", "reason": "probe_ut_failed"})
    schedule.advance(item.prepare_at)

    events = schedule.advance(item.activate_at)

    assert events == []                       # decision taken, nothing to apply
    assert schedule.next_timestamp() is None  # old path stays as it is


def test_rejected_path_reports_the_reason_and_stops_waiting():
    item = plan()
    schedule = HandoverSchedule(
        [item], reader=lambda plan: {"status": "rejected", "reason": "probe_ut_failed"})

    events = schedule.advance(item.prepare_at)

    assert kinds(events) == ["handover_prepare_triggered", "handover_adoption"]
    assert events[1].status == "rejected"
    assert events[1].reason == "probe_ut_failed"
    assert schedule.next_timestamp() is None


def test_missing_result_becomes_timeout_at_the_deadline():
    item = plan()
    schedule = HandoverSchedule([item], reader=None)

    triggered = schedule.advance(item.prepare_at)
    assert kinds(triggered) == ["handover_prepare_triggered"]
    assert schedule.next_timestamp() == item.adoption_deadline

    late = schedule.advance(item.adoption_deadline)
    assert kinds(late) == ["handover_adoption"]
    assert late[0].status == "timeout"
    assert late[0].reason == "deadline_exceeded"


def test_result_arriving_before_the_deadline_is_picked_up_early():
    item = plan()
    answers = [None, {"status": "adopted"}]
    schedule = HandoverSchedule([item], reader=lambda plan: answers.pop(0))

    schedule.advance(item.prepare_at)              # reader returns None -> waiting
    # The next scheduler turn sees the result; the Runner needs that window to
    # prepare the gated tables as one batch.
    early = schedule.advance(item.prepare_at + timedelta(seconds=0.1))
    assert [event.status for event in early if event.kind == "handover_adoption"] == ["adopted"]
    # Nothing is reported twice at the deadline.
    at_deadline = schedule.advance(item.adoption_deadline)
    assert [event for event in at_deadline if event.kind == "handover_adoption"] == []
    assert kinds(schedule.advance(item.activate_at)) == ["handover_activate_ready"]


def test_intents_fire_in_plan_time_order_not_input_order():
    later = plan(handover_id="h-2", prepare=10.0, deadline=12.8, activate=13.0)
    earlier = plan(handover_id="h-1", prepare=3.0, deadline=5.8, activate=6.0)
    schedule = HandoverSchedule([later, earlier], reader=lambda plan: {"status": "adopted"})

    events = schedule.advance(later.prepare_at)

    assert [event.handover_id for event in events if event.kind == "handover_prepare_triggered"] == [
        "h-1", "h-2"]


def test_unknown_status_is_reported_as_rejected():
    item = plan()
    schedule = HandoverSchedule([item], reader=lambda plan: {"status": "weird"})
    events = schedule.advance(item.prepare_at)
    assert events[-1].status == "rejected"


def test_empty_schedule_has_no_work():
    schedule = HandoverSchedule([])
    assert not schedule
    assert schedule.next_timestamp() is None
