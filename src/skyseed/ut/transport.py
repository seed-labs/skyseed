"""UDP transport and attempt de-duplication shared by the three agents.

Two things must behave identically everywhere, so they live here rather than
in each agent:

* **retry** — a retransmission must carry the *same* ``attempt``, otherwise the
  receiver treats it as a new request (the "one side retries, the other side
  thinks it is new" failure the contract warns about);
* **de-duplication** — a repeated attempt returns the cached reply instead of
  re-running the state transition.

Imported two ways: ``skyseed.ut.transport`` in tests, and flat ``import
transport`` inside the agent containers, hence the import fallback below.
"""

from __future__ import annotations

import heapq
import socket
import time
from typing import Any, Callable

try:  # package context (tests)
    from . import protocol
except ImportError:  # container context: /opt/skyseed-ut is on sys.path
    import protocol


class AttemptCache:
    """Remember the reply for (ut, type, handover, attempt) and replay it.

    Idempotency is per *attempt*, not per message: a client that retries at a
    higher attempt is asking for a fresh evaluation, while the same attempt is
    asking "what did you decide last time".
    """

    def __init__(self, ttl: float = 60.0) -> None:
        self._ttl = ttl
        self._entries: dict[tuple, tuple[float, dict[str, Any] | None]] = {}

    @staticmethod
    def key(message: dict[str, Any]) -> tuple:
        return (
            message.get("ut"),
            message.get("type"),
            message.get("handover"),
            message.get("attempt"),
        )

    def _purge(self, now: float) -> None:
        expired = [key for key, (stamp, _reply) in self._entries.items()
                   if now - stamp > self._ttl]
        for key in expired:
            self._entries.pop(key, None)

    def lookup(self, message: dict[str, Any]) -> tuple[bool, dict[str, Any] | None]:
        """Return (seen, cached_reply).  A seen entry may still have no reply."""
        now = time.time()
        self._purge(now)
        entry = self._entries.get(self.key(message))
        if entry is None:
            return False, None
        return True, entry[1]

    def remember(self, message: dict[str, Any], reply: dict[str, Any] | None) -> None:
        self._entries[self.key(message)] = (time.time(), reply)


class TimerQueue:
    """A tiny timer heap driven by the receive loop's timeout.

    One thread, no locks: the loop computes the next wake-up with
    ``next_delay()``, passes it to ``select``/``recvfrom``, then runs whatever
    became due.  ``call_at`` takes an **absolute** instant, which is what the
    protocol needs — T and T-200 ms are absolute moments, not durations.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._heap: list[tuple[float, int, Callable[[], None]]] = []
        self._sequence = 0

    def call_at(self, when: float, action: Callable[[], None]) -> None:
        self._sequence += 1
        heapq.heappush(self._heap, (float(when), self._sequence, action))

    def call_later(self, delay: float, action: Callable[[], None]) -> None:
        self.call_at(self._clock() + max(0.0, delay), action)

    def next_delay(self, default: float = 0.5) -> float:
        """Seconds until the next timer, capped by ``default`` (the idle poll)."""
        if not self._heap:
            return default
        return max(0.0, min(default, self._heap[0][0] - self._clock()))

    def run_due(self) -> int:
        """Run every timer whose moment has passed; return how many ran."""
        now = self._clock()
        ran = 0
        while self._heap and self._heap[0][0] <= now:
            _when, _sequence, action = heapq.heappop(self._heap)
            action()
            ran += 1
        return ran

    def __len__(self) -> int:
        return len(self._heap)


class Transport:
    """One UDP socket with retry and de-duplication helpers."""

    def __init__(
        self,
        bind: tuple[str, int] = ("0.0.0.0", 0),
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(bind)
        self.cache = AttemptCache()
        self._log = log or (lambda _message: None)

    @property
    def port(self) -> int:
        return self.sock.getsockname()[1]

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def send(self, message: dict[str, Any], address: tuple[str, int]) -> bool:
        """Send one datagram; return False when it could not leave the socket.

        A reply can legitimately be unroutable (a PREPARE carrying a wrong
        ``ut_access_address`` makes the satellite answer an address nobody
        owns).  That must not kill the agent, but it must not be silent either:
        the caller decides whether the loss matters.  DRAIN_NOTICE/DRAIN_CANCEL
        losing their datagram changes what S_cur does, so those call sites log
        ``send_failed``; probes ignore the result.
        """
        try:
            self.sock.sendto(protocol.encode(message), address)
            return True
        except OSError as error:
            self._log("send to {} failed: {}".format(address, error))
            return False

    def send_with_retry(
        self,
        message: dict[str, Any],
        address: tuple[str, int],
        retries: int = 3,
        interval: float = 0.5,
    ) -> bool:
        """Retransmit the *identical* datagram; the attempt number never changes.

        Returns True if at least one attempt left the socket.
        """
        wire = protocol.encode(message)
        sent = False
        for attempt in range(retries):
            try:
                self.sock.sendto(wire, address)
                sent = True
            except OSError as error:
                self._log("send to {} failed: {}".format(address, error))
            if attempt + 1 < retries:
                time.sleep(interval)
        self._log("sent {} attempt={} x{}".format(
            message.get("type"), message.get("attempt"), retries))
        return sent

    def receive(self, timeout: float | None = None):
        """Return (message, address) or None.  Malformed packets are dropped."""
        self.sock.settimeout(timeout)
        try:
            data, address = self.sock.recvfrom(65535)
        except socket.timeout:
            return None
        except OSError as error:
            self._log("receive failed: {}".format(error))
            return None
        try:
            return protocol.decode(data), address
        except protocol.ProtocolError as error:
            self._log("dropped malformed datagram from {}: {}".format(address, error))
            return None

    def handle(
        self,
        message: dict[str, Any],
        address: tuple[str, int],
        handler: Callable[[dict[str, Any]], dict[str, Any] | None],
    ) -> None:
        """Run ``handler`` unless this attempt was already answered.

        Three cases, and the middle one is easy to get wrong:

        * **new attempt** — the handler runs, its reply is cached and sent;
        * **duplicate while the first is still in progress** — the cache entry
          exists but has no reply yet, so nothing is sent and the handler is
          *not* re-entered.  The first completion answers, and the client's
          retry (same attempt) picks it up.  Re-entering here would run the
          state transition twice, which is the exact failure this cache exists
          to prevent;
        * **duplicate after completion** — the cached reply is resent to the
          *current* address, so a client whose source port changed still gets
          the answer.

        Entries expire after ``AttemptCache.ttl`` so a long-running agent does
        not accumulate one entry per attempt forever.
        """
        seen, cached = self.cache.lookup(message)
        if seen:
            self._log("duplicate {} attempt={}".format(
                message.get("type"), message.get("attempt")))
            if cached is not None:
                return self.send(cached, address)
            return None
        self.cache.remember(message, None)
        reply = handler(message)
        if reply is not None:
            self.cache.remember(message, reply)
            return self.send(reply, address)
        return None

    def serve(self, timers: "TimerQueue", handler, max_idle: float = 0.5) -> None:
        """Single-threaded loop: wait for a datagram or the next timer.

        ``handler`` takes a message and returns an optional reply, which
        ``handle`` sends back to the sender (and caches for duplicate attempts).
        Everything that must happen at an absolute moment — T, T-200 ms —
        goes through ``timers``, never through ``sleep``.
        """
        while True:
            received = self.receive(timeout=timers.next_delay(max_idle))
            if received is not None:
                message, address = received
                self.handle(message, address, handler)
            timers.run_due()
