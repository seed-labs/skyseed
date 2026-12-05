"""Transport behaviour that all three agents depend on."""

from __future__ import annotations

import time

import pytest

from skyseed.ut import protocol
from skyseed.ut.transport import AttemptCache, Transport


def test_send_to_an_unroutable_address_does_not_kill_the_agent():
    """A reply to a bogus address must degrade to a log line, not an exception."""
    node = Transport(("127.0.0.1", 0))
    try:
        message = protocol.build(protocol.PREPARED, "ut1", {"sat": "s2", "ok": False},
                                 handover="h-1")
        # 192.0.2.0/24 is TEST-NET-1: guaranteed not to be routable here.
        assert node.send(message, ("192.0.2.1", 9101)) is False
    finally:
        node.close()


def test_socket_still_receives_after_a_failed_send():
    """Regression for the agent that died on one unroutable reply."""
    server = Transport(("127.0.0.1", 0))
    client = Transport(("127.0.0.1", 0))
    try:
        message = protocol.build(protocol.PREPARED, "ut1", {"sat": "s2", "ok": False},
                                 handover="h-1")
        client.send(message, ("192.0.2.1", 9101))          # fails
        assert client.send(message, ("127.0.0.1", server.port)) is True
        assert server.receive(timeout=1.0) is not None     # loop still alive
    finally:
        server.close()
        client.close()


def test_loopback_roundtrip():
    server = Transport(("127.0.0.1", 0))
    client = Transport(("127.0.0.1", 0))
    try:
        message = protocol.build(protocol.READY, "ut1",
                                 {"session": "s-1", "lease_expiry": 1.0})
        client.send(message, ("127.0.0.1", server.port))
        received = server.receive(timeout=1.0)
        assert received is not None
        decoded, address = received
        assert decoded["type"] == protocol.READY
        assert address[0] == "127.0.0.1"
    finally:
        server.close()
        client.close()


def test_receive_drops_malformed_without_raising():
    server = Transport(("127.0.0.1", 0))
    client = Transport(("127.0.0.1", 0))
    try:
        client.sock.sendto(b"garbage", ("127.0.0.1", server.port))
        assert server.receive(timeout=0.3) is None
    finally:
        server.close()
        client.close()


def test_retry_resends_identical_attempt():
    """A retransmission must not bump attempt, or the peer sees a new request."""
    server = Transport(("127.0.0.1", 0))
    client = Transport(("127.0.0.1", 0))
    try:
        message = protocol.build(protocol.REGISTER, "ut1",
                                 {"zone": "z", "access_address": "172.31.0.2"},
                                 attempt=2)
        client.send_with_retry(message, ("127.0.0.1", server.port), retries=2, interval=0.01)
        first = server.receive(timeout=1.0)
        second = server.receive(timeout=1.0)
        assert first is not None and second is not None
        assert first[0]["attempt"] == 2 and second[0]["attempt"] == 2
    finally:
        server.close()
        client.close()


def test_cache_replays_the_same_reply():
    cache = AttemptCache()
    message = protocol.build(protocol.PREPARE, "ut1",
                             {"session": "s", "target_sat": "s2", "ut_access_address": "a"},
                             attempt=1, handover="h-1")
    seen, reply = cache.lookup(message)
    assert (seen, reply) == (False, None)

    cache.remember(message, {"type": protocol.PREPARED})
    seen, reply = cache.lookup(message)
    assert seen is True
    assert reply == {"type": protocol.PREPARED}


def test_cache_key_includes_handover_and_attempt():
    cache = AttemptCache()
    base = protocol.build(protocol.COMPLETE, "ut1", {"sat": "s2", "service_address": "u"},
                          attempt=1, handover="h-1")
    other_handover = dict(base, handover="h-2")
    other_attempt = dict(base, attempt=2)

    cache.remember(base, {"ok": 1})
    assert cache.lookup(other_handover)[0] is False
    assert cache.lookup(other_attempt)[0] is False


def test_duplicate_while_in_flight_is_dropped_not_reentered():
    """The middle case: seen but not yet answered.

    Re-entering the handler here would run the state transition twice, which is
    exactly what the cache exists to prevent.  Nothing is sent either — the
    caller's retry (same attempt) collects the eventual reply.
    """
    server = Transport(("127.0.0.1", 0))
    client = Transport(("127.0.0.1", 0))
    calls = []
    try:
        message = protocol.build(protocol.CONFIRM, "ut1",
                                 {"session": "s", "service_address": "u"}, attempt=1)
        server.cache.remember(message, None)          # first request in progress
        server.handle(message, ("127.0.0.1", client.port), lambda msg: calls.append(1))
        assert calls == []
        assert client.receive(timeout=0.2) is None
    finally:
        server.close()
        client.close()


def test_cache_entry_expires():
    cache = AttemptCache(ttl=0.05)
    message = protocol.build(protocol.READY, "ut1",
                             {"session": "s", "lease_expiry": 1.0}, attempt=1)
    cache.remember(message, {"ok": True})
    assert cache.lookup(message)[0] is True
    time.sleep(0.1)
    assert cache.lookup(message)[0] is False


def test_handle_runs_once_and_resends_cached_reply():
    server = Transport(("127.0.0.1", 0))
    client = Transport(("127.0.0.1", 0))
    calls = []

    def handler(message):
        calls.append(message["attempt"])
        return protocol.build(protocol.READY, "ut1", {"session": "s", "lease_expiry": 9.0})

    try:
        server_address = ("127.0.0.1", server.port)
        message = protocol.build(protocol.CONFIRM, "ut1",
                                 {"session": "s", "service_address": "u"}, attempt=1)

        def roundtrip():
            client.send(message, server_address)
            received = server.receive(timeout=1.0)
            assert received is not None
            decoded, sender = received
            server.handle(decoded, sender, handler)
            return client.receive(timeout=1.0)

        first = roundtrip()
        second = roundtrip()

        # The handler ran once; the duplicate got the cached reply nonetheless.
        assert calls == [1]
        assert first is not None and second is not None
        assert first[0]["type"] == protocol.READY
        assert second[0]["type"] == protocol.READY
    finally:
        server.close()
        client.close()
