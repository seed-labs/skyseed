"""The envelope is the contract all three agents share."""

from __future__ import annotations

import json

import pytest

from skyseed.ut import protocol
from skyseed.ut.protocol import ProtocolError


def test_roundtrip_carries_everything():
    message = protocol.build(
        protocol.PREPARE, "ut1",
        {"session": "s-1", "target_sat": "s2", "ut_access_address": "172.31.1.2"},
        attempt=3, handover="h-7",
    )
    decoded = protocol.decode(protocol.encode(message))
    assert decoded["type"] == protocol.PREPARE
    assert decoded["attempt"] == 3
    assert decoded["handover"] == "h-7"
    assert decoded["payload"]["ut_access_address"] == "172.31.1.2"


def test_nine_control_types_plus_two_probes():
    assert len(protocol.CONTROL_TYPES) == 9
    assert len(protocol.PROBE_TYPES) == 2
    assert set(protocol.MESSAGE_TYPES) == set(protocol.REQUIRED_PAYLOAD)
    # Probes must not be mistaken for control messages.
    assert not set(protocol.PROBE_TYPES) & set(protocol.CONTROL_TYPES)


def test_unknown_type_is_rejected():
    message = protocol.build("NOT_A_TYPE", "ut1", {})
    with pytest.raises(ProtocolError):
        protocol.decode(protocol.encode(message))


def test_wrong_version_is_rejected():
    message = protocol.build(protocol.READY, "ut1", {"session": "s-1", "lease_expiry": 1})
    message["v"] = 99
    with pytest.raises(ProtocolError):
        protocol.decode(protocol.encode(message))


def test_missing_payload_field_is_rejected():
    # session and target_sat are present, so the complaint must name the one
    # that is actually missing.
    message = protocol.build(protocol.PREPARE, "ut1",
                             {"session": "s-1", "target_sat": "s2"})
    with pytest.raises(ProtocolError) as error:
        protocol.decode(protocol.encode(message))
    assert "ut_access_address" in str(error.value)


def test_handover_messages_require_a_handover_id():
    message = protocol.build(protocol.DRAIN_NOTICE, "ut1",
                             {"activate_at": 1.0, "grace_seconds": 1})
    with pytest.raises(ProtocolError):
        protocol.decode(protocol.encode(message))


def test_offer_candidates_are_optional_and_validated():
    base = {"session": "s-1", "service_address": "10.64.1.10"}
    plain = protocol.build(protocol.OFFER, "ut1", base)
    assert protocol.decode(protocol.encode(plain))["payload"] == base

    carried = protocol.build(protocol.OFFER, "ut1",
                             {**base, "candidates": ["gs-a", "gs-b", "gs-c"]})
    decoded = protocol.decode(protocol.encode(carried))
    assert decoded["payload"]["candidates"] == ["gs-a", "gs-b", "gs-c"]

    for bad in ("gs-a", [], [""], ["gs-a", 2], {"gs": "a"}):
        message = protocol.build(protocol.OFFER, "ut1", {**base, "candidates": bad})
        with pytest.raises(ProtocolError):
            protocol.decode(protocol.encode(message))


def test_bad_attempt_is_rejected():
    message = protocol.build(protocol.READY, "ut1", {"session": "s-1", "lease_expiry": 1})
    message["attempt"] = 0
    with pytest.raises(ProtocolError):
        protocol.decode(protocol.encode(message))


def test_non_json_is_rejected():
    with pytest.raises(ProtocolError):
        protocol.decode(b"not json at all")


def test_expiry_helpers_read_permit_and_payload():
    permit = protocol.build(
        protocol.PREPARE, "ut1",
        {"session": "s", "target_sat": "s2", "ut_access_address": "a",
         "permit": {"expires": 100.0}},
        handover="h-1",
    )
    assert protocol.expires_at(permit) == 100.0
    assert protocol.is_expired(permit, now=50.0) is False
    assert protocol.is_expired(permit, now=100.0) is True

    prepared = protocol.build(
        protocol.PREPARED, "ut1", {"sat": "s2", "ok": True, "expires": 5.0},
        handover="h-1",
    )
    assert protocol.expires_at(prepared) == 5.0


def test_message_is_a_single_line_for_udp():
    message = protocol.build(protocol.COMPLETE, "ut1",
                             {"sat": "s2", "service_address": "10.64.1.10"},
                             handover="h-1")
    wire = protocol.encode(message)
    assert wire.count(b"\n") == 1 and wire.endswith(b"\n")
    assert json.loads(wire.decode())["type"] == protocol.COMPLETE
