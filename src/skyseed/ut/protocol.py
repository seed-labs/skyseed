"""Wire format for the M1 control channel.

Every message is a single JSON object carried in one UDP datagram.  This module
owns the envelope and its validation so that all three agents (UT, satellite,
GS) accept and reject messages identically — a disagreement here would show up
as one side acting on a message the other side considers malformed.

Message set (9): REGISTER/OFFER/CONFIRM/READY, PREPARE/PREPARED/COMPLETE,
DRAIN_NOTICE/DRAIN_CANCEL.  See M1-状态机与消息格式.md §2.
"""

from __future__ import annotations

import json
import time
from typing import Any

VERSION = 1

REGISTER = "REGISTER"
OFFER = "OFFER"
CONFIRM = "CONFIRM"
READY = "READY"
PREPARE = "PREPARE"
PREPARED = "PREPARED"
COMPLETE = "COMPLETE"
DRAIN_NOTICE = "DRAIN_NOTICE"
DRAIN_CANCEL = "DRAIN_CANCEL"

# The nine control messages that drive the state machines.  Probes are *not*
# part of them: they only ask "is this path alive right now" and never change
# a state, so they reuse the envelope without joining the contract.
CONTROL_TYPES = (
    REGISTER, OFFER, CONFIRM, READY,
    PREPARE, PREPARED, COMPLETE,
    DRAIN_NOTICE, DRAIN_CANCEL,
)

PROBE = "PROBE"
PROBE_ACK = "PROBE_ACK"
PROBE_TYPES = (PROBE, PROBE_ACK)

MESSAGE_TYPES = CONTROL_TYPES + PROBE_TYPES

# Payload fields every message of that type must carry.  Kept minimal on
# purpose: the agents validate semantics, this only rejects structurally
# incomplete messages before any state can be touched.
REQUIRED_PAYLOAD = {
    REGISTER: ("zone", "access_address"),
    OFFER: ("session", "service_address"),
    CONFIRM: ("session", "service_address"),
    READY: ("session", "lease_expiry"),
    PREPARE: ("session", "target_sat", "ut_access_address"),
    PREPARED: ("sat", "ok"),
    COMPLETE: ("sat", "service_address"),
    DRAIN_NOTICE: ("activate_at", "grace_seconds"),
    DRAIN_CANCEL: (),
    PROBE: (),
    PROBE_ACK: (),
}

# Messages that only make sense inside one handover.
HANDOVER_REQUIRED = (PREPARED, COMPLETE, DRAIN_NOTICE, DRAIN_CANCEL, PROBE, PROBE_ACK)


class ProtocolError(ValueError):
    """A message that must not be acted on."""


def build(
    message_type: str,
    ut: str,
    payload: dict[str, Any] | None = None,
    *,
    attempt: int = 1,
    handover: str | None = None,
    ts: float | None = None,
) -> dict[str, Any]:
    """Create one envelope.  ``ts`` is local and only used for logging."""
    return {
        "v": VERSION,
        "type": message_type,
        "ut": ut,
        "attempt": int(attempt),
        "handover": handover,
        "ts": float(time.time() if ts is None else ts),
        "payload": {} if payload is None else dict(payload),
    }


def encode(message: dict[str, Any]) -> bytes:
    """Serialise one message for a UDP datagram (newline terminated)."""
    return (json.dumps(message, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")


def decode(data: bytes | str) -> dict[str, Any]:
    """Parse and validate one datagram; raise ProtocolError on anything odd."""
    if isinstance(data, bytes):
        try:
            raw = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ProtocolError("message is not UTF-8: {}".format(error)) from error
    else:
        raw = data

    try:
        message = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ProtocolError("message is not JSON: {}".format(error)) from error

    if not isinstance(message, dict):
        raise ProtocolError("message must be a JSON object")

    version = message.get("v")
    if version != VERSION:
        raise ProtocolError("unsupported protocol version: {!r}".format(version))

    message_type = message.get("type")
    if message_type not in MESSAGE_TYPES:
        raise ProtocolError("unknown message type: {!r}".format(message_type))

    ut = message.get("ut")
    if not isinstance(ut, str) or not ut:
        raise ProtocolError("ut must be a non-empty string")

    attempt = message.get("attempt")
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
        raise ProtocolError("attempt must be a positive integer")

    payload = message.get("payload")
    if not isinstance(payload, dict):
        raise ProtocolError("payload must be an object")

    for field in REQUIRED_PAYLOAD[message_type]:
        if field not in payload:
            raise ProtocolError(
                "{} is missing payload field {!r}".format(message_type, field))

    if message_type == OFFER and "candidates" in payload:
        candidates = payload["candidates"]
        if (not isinstance(candidates, list) or not candidates
                or not all(isinstance(item, str) and item for item in candidates)):
            raise ProtocolError("OFFER candidates must be a non-empty list of GS ids")

    if message_type in HANDOVER_REQUIRED:
        handover = message.get("handover")
        if not isinstance(handover, str) or not handover:
            raise ProtocolError("{} requires a handover id".format(message_type))

    return message


def expires_at(message: dict[str, Any]) -> float | None:
    """Absolute expiry carried in a payload, if any (permit or PREPARED)."""
    payload = message.get("payload", {})
    permit = payload.get("permit")
    if isinstance(permit, dict) and "expires" in permit:
        return float(permit["expires"])
    if "expires" in payload:
        return float(payload["expires"])
    return None


def is_expired(message: dict[str, Any], now: float | None = None) -> bool:
    """True when the message carries an expiry that has already passed."""
    expiry = expires_at(message)
    if expiry is None:
        return False
    return (time.time() if now is None else now) >= expiry
