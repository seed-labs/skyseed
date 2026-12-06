"""Trigger and deadline scheduling for accepted handover intents.

Pure logic on plan time: the Runner records whatever this returns.  No
data-plane action happens here — step 3 only hands the intent to the
observation stream; the veth work belongs to the attachment adapter.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import heapq


@dataclass(frozen=True)
class HandoverEvent:
    kind: str
    handover_id: str
    attempt: int
    target_sat: str
    status: str | None = None
    reason: str | None = None


class HandoverSchedule:
    """Ordered intents, their prepare triggers and their adoption deadlines.

    Ordering is ``(prepare_at, handover_id, attempt)``: plan time first, then a
    deterministic tie-break so two runs with the same plans behave identically.
    """

    def __init__(self, plans=(), reader=None):
        self._prepare = []
        self._waiting = {}
        self._deadlines = []
        self._ready = []
        self._reader = reader
        self._next_poll = None
        for plan in plans:
            heapq.heappush(self._prepare,
                           (plan.prepare_at, plan.handover_id, plan.attempt, plan))

    def __bool__(self):
        return bool(self._prepare or self._waiting or self._ready)

    def next_timestamp(self):
        """Earliest moment with work, or None when everything is resolved."""
        candidates = []
        if self._prepare:
            candidates.append(self._prepare[0][0])
        if self._waiting:
            candidates.append(min(plan.adoption_deadline for plan in self._waiting.values()))
        if self._ready:
            candidates.append(self._ready[0][0])
        return min(candidates) if candidates else None

    def advance(self, now: datetime):
        """Return every event due at or before ``now``, in trigger/deadline order."""
        events = []
        # An adoption result can exist long before its deadline. Reporting it
        # early lets the Runner prepare the gated tables inside the batch
        # window instead of the last 200 ms. Polling is throttled because this
        # runs on every scheduler turn.
        if self._waiting and (self._next_poll is None or now >= self._next_poll):
            self._next_poll = now + timedelta(milliseconds=20)
            for key, plan in list(self._waiting.items()):
                result = self._reader(plan) if self._reader is not None else None
                if result is None:
                    continue
                del self._waiting[key]
                event = self._adoption_event(plan, result)
                events.append(event)
                if event.status == "adopted":
                    heapq.heappush(self._ready, (plan.activate_at, *key, plan))

        while self._prepare and self._prepare[0][0] <= now:
            _, handover_id, attempt, plan = heapq.heappop(self._prepare)
            events.append(HandoverEvent("handover_prepare_triggered",
                                        handover_id, attempt, plan.target_sat))
            result = self._reader(plan) if self._reader is not None else None
            if result is None:
                self._waiting[(handover_id, attempt)] = plan
                heapq.heappush(self._deadlines, (plan.adoption_deadline, handover_id, attempt))
            else:
                event = self._adoption_event(plan, result)
                events.append(event)
                if event.status == "adopted":
                    heapq.heappush(self._ready, (plan.activate_at, handover_id, attempt, plan))

        while self._deadlines and self._deadlines[0][0] <= now:
            _, handover_id, attempt = heapq.heappop(self._deadlines)
            plan = self._waiting.pop((handover_id, attempt), None)
            if plan is None:
                continue
            result = self._reader(plan) if self._reader is not None else None
            if result is None:
                events.append(HandoverEvent("handover_adoption", handover_id, attempt,
                                            plan.target_sat, status="timeout",
                                            reason="deadline_exceeded"))
            else:
                event = self._adoption_event(plan, result)
                events.append(event)
                if event.status == "adopted":
                    heapq.heappush(self._ready, (plan.activate_at, handover_id, attempt, plan))
        while self._ready and self._ready[0][0] <= now:
            _, handover_id, attempt, plan = heapq.heappop(self._ready)
            # Step 3 records the decision; applying it is step 4's job.
            events.append(HandoverEvent("handover_activate_ready", handover_id, attempt,
                                        plan.target_sat))
        return events

    @staticmethod
    def _adoption_event(plan, result):
        status = "rejected"
        reason = None
        if isinstance(result, Mapping):
            candidate = str(result.get("status", "rejected"))
            if candidate in {"adopted", "rejected", "timeout"}:
                status = candidate
            reason = result.get("reason")
        return HandoverEvent("handover_adoption", plan.handover_id, plan.attempt,
                             plan.target_sat, status=status, reason=reason)
