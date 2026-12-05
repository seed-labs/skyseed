"""Permit signatures: the one thing a satellite trusts before preparing."""

from __future__ import annotations

import pytest

from skyseed.ut import signing

KEY = "zone-a-shared-key"
HANDOVER = "h-ut1-1"
SERVICE = "10.64.1.10"
T = 1762900000.0


def test_sign_then_verify():
    signature = signing.sign(KEY, HANDOVER, SERVICE, T)
    assert signing.verify(KEY, HANDOVER, SERVICE, T, signature)


def test_signature_binds_every_field():
    signature = signing.sign(KEY, HANDOVER, SERVICE, T)
    assert not signing.verify(KEY, "h-other", SERVICE, T, signature)
    assert not signing.verify(KEY, HANDOVER, "10.64.9.9", T, signature)
    assert not signing.verify(KEY, HANDOVER, SERVICE, T + 1, signature)


def test_wrong_key_is_rejected():
    signature = signing.sign("another-key", HANDOVER, SERVICE, T)
    assert not signing.verify(KEY, HANDOVER, SERVICE, T, signature)


def test_empty_or_malformed_signature_is_rejected():
    assert not signing.verify(KEY, HANDOVER, SERVICE, T, "")
    assert not signing.verify(KEY, HANDOVER, SERVICE, T, None)
    assert not signing.verify(KEY, HANDOVER, SERVICE, T, "not-hex")


def test_signature_is_stable_across_calls():
    first = signing.sign(KEY, HANDOVER, SERVICE, T)
    second = signing.sign(KEY, HANDOVER, SERVICE, T)
    assert first == second
    assert len(first) == 64


def test_bytes_and_str_keys_agree():
    assert (signing.sign(KEY.encode(), HANDOVER, SERVICE, T)
            == signing.sign(KEY, HANDOVER, SERVICE, T))


def test_float_formatting_is_part_of_the_contract():
    """A verifier that formats activate_at differently must not accidentally pass."""
    signature = signing.sign(KEY, HANDOVER, SERVICE, T)
    assert signing.verify(KEY, HANDOVER, SERVICE, float(int(T)), signature)
    with pytest.raises(ValueError):
        signing.sign(KEY, HANDOVER, SERVICE, "not-a-number")
