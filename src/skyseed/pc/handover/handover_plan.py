"""Plan-driven handover intents: candidates with their own lifetime.

A handover record is *intent*, not a forwarding rule.  RoutePlan says what the
data plane does; this file says which satellite the UT is *expected* to move to,
and the Runner decides at execution time whether the candidate was adopted.
Keeping the two apart prevents a candidate that was never adopted from looking
like a rule that should have taken effect.

The signature here is **plan integrity**, not authorisation: it proves the
record was not altered between planning and loading.  See the integration
document for the threat model.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Mapping

from ..physical.physical_results import utc_time

# Execution records for a handover use their own kind.  RoutePlan events already
# carry an ``adoptions`` field (Runner instruction adoption); reusing "adoption"
# would make the two indistinguishable in execution.jsonl.
HANDOVER_ADOPTION_KIND = "handover_adoption"

# A candidate needs at least this long between preparation and activation for
# the probe round trip to be meaningful.
MIN_PREPARE_SECONDS = 2.0

# Probe defaults; a plan may override them through probe_config.
DEFAULT_PROBE = {"port": 9999, "retries": 2, "timeout_ms": 300}

SIGNED_FIELDS = (
    "handover_id",
    "attempt",
    "ut_id",
    "target_sat",
    "prepare_at",
    "adoption_deadline",
    "activate_at",
    "grace_s",
)


class HandoverPlanError(ValueError):
    """A rejected handover record, carrying the machine-readable reason."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        super().__init__(f"{reason}: {detail}" if detail else reason)


def _canonical(plan: "HandoverPlan") -> bytes:
    """Stable bytes for signing: sorted keys, UTC ISO with milliseconds."""
    payload = {
        "handover_id": plan.handover_id,
        "attempt": int(plan.attempt),
        "ut_id": plan.ut_id,
        "target_sat": plan.target_sat,
        "prepare_at": utc_time(plan.prepare_at).isoformat(timespec="milliseconds"),
        "adoption_deadline": utc_time(plan.adoption_deadline).isoformat(timespec="milliseconds"),
        "activate_at": utc_time(plan.activate_at).isoformat(timespec="milliseconds"),
        "grace_s": "{:.6f}".format(float(plan.grace_s)),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _key_bytes(key) -> bytes:
    return key.encode("utf-8") if isinstance(key, str) else bytes(key)


def plan_signature(plan: "HandoverPlan", key) -> str:
    """HMAC-SHA256 over the signed fields."""
    return hmac.new(_key_bytes(key), _canonical(plan), hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class HandoverPlan:
    """One candidate handover; immutable, like every other plan record."""

    handover_id: str
    attempt: int
    ut_id: str
    target_sat: str
    prepare_at: datetime
    adoption_deadline: datetime
    activate_at: datetime
    grace_s: float
    plan_sig: str
    signer: str | None = None
    zone: str | None = None
    probe_config: Mapping | None = None
    created_at: datetime | None = None

    def __post_init__(self):
        if not isinstance(self.handover_id, str) or not self.handover_id:
            raise HandoverPlanError("invalid_timeline", "handover_id must be non-empty")
        if not isinstance(self.ut_id, str) or not self.ut_id:
            raise HandoverPlanError("invalid_timeline", "ut_id must be non-empty")
        if not isinstance(self.target_sat, str) or not self.target_sat:
            raise HandoverPlanError("invalid_timeline", "target_sat must be non-empty")
        if not isinstance(self.attempt, int) or isinstance(self.attempt, bool) or self.attempt < 1:
            raise HandoverPlanError("invalid_timeline", "attempt must be a positive integer")
        if float(self.grace_s) < 0:
            raise HandoverPlanError("invalid_timeline", "grace_s must not be negative")

        object.__setattr__(self, "prepare_at", utc_time(self.prepare_at))
        object.__setattr__(self, "adoption_deadline", utc_time(self.adoption_deadline))
        object.__setattr__(self, "activate_at", utc_time(self.activate_at))
        if self.created_at is not None:
            object.__setattr__(self, "created_at", utc_time(self.created_at))
        object.__setattr__(self, "grace_s", float(self.grace_s))
        if self.probe_config is not None:
            object.__setattr__(self, "probe_config", dict(self.probe_config))

        if not (self.prepare_at < self.adoption_deadline <= self.activate_at):
            raise HandoverPlanError(
                "invalid_timeline",
                "requires prepare_at < adoption_deadline <= activate_at")
        if (self.activate_at - self.prepare_at).total_seconds() < MIN_PREPARE_SECONDS:
            raise HandoverPlanError(
                "invalid_timeline",
                f"needs at least {MIN_PREPARE_SECONDS:g}s between prepare_at and activate_at")

    # The plan envelope needs a start/end; they derive from the intent itself.
    @property
    def start_time(self) -> datetime:
        return self.prepare_at

    @property
    def end_time(self) -> datetime:
        return self.activate_at + timedelta(seconds=self.grace_s)

    @property
    def probe(self) -> dict:
        """Effective probe settings: plan override on top of the defaults."""
        merged = dict(DEFAULT_PROBE)
        if self.probe_config:
            merged.update(self.probe_config)
        return merged

    def verify(self, key) -> None:
        """Raise ``plan_signature_mismatch`` when the record was altered."""
        expected = plan_signature(self, key)
        if not isinstance(self.plan_sig, str) or not hmac.compare_digest(expected, self.plan_sig.lower()):
            raise HandoverPlanError("plan_signature_mismatch",
                                    f"handover {self.handover_id!r} attempt {self.attempt}")

    def signed(self, key, *, signer: str | None = None) -> "HandoverPlan":
        """Return a copy carrying a fresh signature."""
        unsigned = replace(self, plan_sig="", signer=signer if signer is not None else self.signer)
        return replace(unsigned, plan_sig=plan_signature(unsigned, key))

    @classmethod
    def create(cls, *, handover_id: str, attempt: int, ut_id: str, target_sat: str,
               prepare_at: datetime, adoption_deadline: datetime, activate_at: datetime,
               grace_s: float, key, signer: str | None = None, zone: str | None = None,
               probe_config: Mapping | None = None,
               created_at: datetime | None = None) -> "HandoverPlan":
        """Build and sign one intent in a single step."""
        unsigned = cls(handover_id, attempt, ut_id, target_sat, prepare_at,
                       adoption_deadline, activate_at, grace_s, "",
                       signer=signer, zone=zone, probe_config=probe_config,
                       created_at=created_at)
        return unsigned.signed(key)


def validate_handovers(plans, key):
    """Verify signatures and reject overlapping intents per UT.

    Returns ``(accepted, rejected)`` where ``rejected`` is a list of
    ``(plan, reason)``.  Only the **later** record of an overlapping pair is
    rejected; the earlier one stays accepted, so one bad intent cannot discard
    a whole batch.

    Overlap uses ``[prepare_at, activate_at + grace]``: during grace the old
    veth is still present, so a new handover starting inside that window would
    fight it for the same access address.
    """
    accepted = []
    rejected = []
    last_end: dict[str, datetime] = {}
    for plan in sorted(plans, key=lambda item: (item.prepare_at, item.handover_id, item.attempt)):
        try:
            plan.verify(key)
        except HandoverPlanError as error:
            rejected.append((plan, error.reason))
            continue
        end = plan.end_time
        previous = last_end.get(plan.ut_id)
        if previous is not None and plan.prepare_at <= previous:
            rejected.append((plan, "overlapping_handover"))
            continue
        accepted.append(plan)
        last_end[plan.ut_id] = end
    return accepted, rejected
