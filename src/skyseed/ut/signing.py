"""Message signatures for the M1 control channel.

M1 uses a **pre-shared key** with HMAC-SHA256 over the fields the permit binds
together: the handover id, the service address and the activation instant.
Everything is standard library (``hmac``/``hashlib``) so the agents keep the
"no third-party dependency" rule.

Production should move to an asymmetric scheme (a GS private key, a public key
distributed to the satellites).  Only this module changes then: call sites use
``sign`` / ``verify`` and never touch the primitive.
"""

from __future__ import annotations

import hashlib
import hmac

# The fields a permit commits to.  Keeping the list here means the signing and
# the verification side cannot drift apart.
_SIGNED_FIELDS = ("handover", "service_address", "activate_at")


def _canonical(handover: str, service_address: str, activate_at: float) -> bytes:
    """One unambiguous byte string: newline separated, fixed field order."""
    return "\n".join([
        str(handover),
        str(service_address),
        "{:.6f}".format(float(activate_at)),
    ]).encode("utf-8")


def _key_bytes(key) -> bytes:
    return key.encode("utf-8") if isinstance(key, str) else bytes(key)


def sign(key, handover: str, service_address: str, activate_at: float) -> str:
    """Return the hex signature a GS puts into a permit."""
    digest = hmac.new(_key_bytes(key), _canonical(handover, service_address, activate_at),
                      hashlib.sha256)
    return digest.hexdigest()


def verify(key, handover: str, service_address: str, activate_at: float,
           signature: str) -> bool:
    """Constant-time check.  A missing or malformed signature is a failure."""
    if not isinstance(signature, str) or not signature:
        return False
    expected = sign(key, handover, service_address, activate_at)
    return hmac.compare_digest(expected, signature.lower())


def signed_fields() -> tuple[str, ...]:
    """The tuple that must match between signer and verifier."""
    return _SIGNED_FIELDS
