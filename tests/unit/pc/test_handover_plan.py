"""Handover intent plans: round trip, signature and timeline rules.

These four checks are the step-1 acceptance for the S4 integration: a record
must survive save/load unchanged, its signature must verify, tampering must be
reported as ``plan_signature_mismatch`` and a bad timeline as
``invalid_timeline``.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from skyseed import HandoverPlan, HandoverPlanError, load_plans, save_plans
from skyseed.pc.handover import validate_handovers

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
KEY = "k" * 32


def handover(**overrides):
    values = dict(
        handover_id="h-ut1-1", attempt=1, ut_id="ut1", target_sat="s4-orbit-006-satellite-0001",
        prepare_at=START + timedelta(seconds=3),
        adoption_deadline=START + timedelta(seconds=5.8),
        activate_at=START + timedelta(seconds=6),
        grace_s=2.0, key=KEY, signer="example-2026", zone="zone-b16-c033",
        probe_config={"port": 9999, "retries": 2, "timeout_ms": 300},
        created_at=START,
    )
    values.update(overrides)
    return HandoverPlan.create(**values)


def write(path, plan):
    save_plans(path, iter((plan,)))
    return path


def test_roundtrip_keeps_every_field(tmp_path):
    plan = handover()
    restored, = load_plans(write(tmp_path / "handover.plan", plan))

    assert isinstance(restored, HandoverPlan)
    for name in ("handover_id", "attempt", "ut_id", "target_sat", "prepare_at",
                 "adoption_deadline", "activate_at", "grace_s", "plan_sig",
                 "signer", "zone", "probe_config", "created_at"):
        assert getattr(restored, name) == getattr(plan, name), name
    # The envelope's start/end derive from the intent, not from stored fields.
    assert restored.start_time == plan.prepare_at
    assert restored.end_time == plan.activate_at + timedelta(seconds=plan.grace_s)


def test_signature_verifies_with_the_right_key():
    plan = handover()
    plan.verify(KEY)                      # does not raise

    with pytest.raises(HandoverPlanError) as error:
        plan.verify("another-key")
    assert error.value.reason == "plan_signature_mismatch"


def test_signature_is_deterministic_and_covers_the_intent():
    plan = handover()
    assert plan.signed(KEY).plan_sig == plan.plan_sig
    # Changing a signed field while keeping the old signature must fail.
    moved = replace(plan, activate_at=START + timedelta(seconds=7))
    with pytest.raises(HandoverPlanError) as error:
        moved.verify(KEY)
    assert error.value.reason == "plan_signature_mismatch"


def test_tampered_signature_in_the_file_is_reported(tmp_path):
    path = write(tmp_path / "handover.plan", handover())
    records = path.read_text().splitlines()
    header, record, end = records
    body = json.loads(record)
    body["plan_sig"] = ("0" if body["plan_sig"][0] != "0" else "1") + body["plan_sig"][1:]
    path.write_text("\n".join([header, json.dumps(body), end]) + "\n")

    loaded, = load_plans(path)
    with pytest.raises(HandoverPlanError) as error:
        loaded.verify(KEY)
    assert error.value.reason == "plan_signature_mismatch"


def test_tampered_target_is_reported_even_with_an_untouched_signature(tmp_path):
    """The signature covers the intent, not just the file bytes."""
    path = write(tmp_path / "handover.plan", handover())
    header, record, end = path.read_text().splitlines()
    body = json.loads(record)
    body["target_sat"] = "s4-orbit-006-satellite-9999"
    path.write_text("\n".join([header, json.dumps(body), end]) + "\n")

    loaded, = load_plans(path)
    with pytest.raises(HandoverPlanError) as error:
        loaded.verify(KEY)
    assert error.value.reason == "plan_signature_mismatch"


@pytest.mark.parametrize("overrides", [
    {"adoption_deadline": START + timedelta(seconds=6.5)},   # after activate_at
    {"adoption_deadline": START + timedelta(seconds=3)},     # not after prepare_at
    {"activate_at": START + timedelta(seconds=4.5)},         # only 1.5 s to prepare
])
def test_invalid_timeline_is_rejected_at_construction(overrides):
    with pytest.raises(HandoverPlanError) as error:
        handover(**overrides)
    assert error.value.reason == "invalid_timeline"


def test_invalid_timeline_is_rejected_at_load(tmp_path):
    path = write(tmp_path / "handover.plan", handover())
    header, record, end = path.read_text().splitlines()
    body = json.loads(record)
    body["activate_at"] = (START + timedelta(seconds=4)).isoformat()   # too close to prepare
    path.write_text("\n".join([header, json.dumps(body), end]) + "\n")

    with pytest.raises(HandoverPlanError) as error:
        list(load_plans(path))
    assert error.value.reason == "invalid_timeline"


def test_probe_defaults_apply_when_the_plan_has_none():
    plan = handover(probe_config=None)
    assert plan.probe == {"port": 9999, "retries": 2, "timeout_ms": 300}
    overridden = handover(probe_config={"timeout_ms": 500})
    assert overridden.probe["timeout_ms"] == 500
    assert overridden.probe["retries"] == 2


def later(**overrides):
    values = dict(
        handover_id="h-ut1-2", attempt=1,
        prepare_at=START + timedelta(seconds=20),
        adoption_deadline=START + timedelta(seconds=22.8),
        activate_at=START + timedelta(seconds=23),
    )
    values.update(overrides)
    return handover(**values)


def test_validate_accepts_disjoint_handovers_for_the_same_ut():
    first, second = handover(), later()
    accepted, rejected = validate_handovers([second, first], KEY)   # input order irrelevant
    assert [plan.handover_id for plan in accepted] == ["h-ut1-1", "h-ut1-2"]
    assert rejected == []


def test_overlap_inside_the_grace_window_rejects_only_the_later_record():
    # The first occupies [prepare_at, activate_at + grace] = [+3s, +8s].
    first = handover()
    second = later(handover_id="h-ut1-2", prepare_at=START + timedelta(seconds=7),
                   adoption_deadline=START + timedelta(seconds=9.8),
                   activate_at=START + timedelta(seconds=10))
    accepted, rejected = validate_handovers([first, second], KEY)

    assert [plan.handover_id for plan in accepted] == ["h-ut1-1"]
    assert [(plan.handover_id, reason) for plan, reason in rejected] == [
        ("h-ut1-2", "overlapping_handover")]


def test_different_uts_may_overlap():
    other = later(handover_id="h-ut2-1", ut_id="ut2",
                  prepare_at=START + timedelta(seconds=4),
                  adoption_deadline=START + timedelta(seconds=5.8),
                  activate_at=START + timedelta(seconds=6))
    accepted, rejected = validate_handovers([handover(), other], KEY)
    assert len(accepted) == 2 and rejected == []


def test_tampered_signature_is_rejected_at_load():
    tampered = replace(handover(), plan_sig="0" * 64)
    accepted, rejected = validate_handovers([tampered], KEY)
    assert accepted == []
    assert [(plan.handover_id, reason) for plan, reason in rejected] == [
        ("h-ut1-1", "plan_signature_mismatch")]
