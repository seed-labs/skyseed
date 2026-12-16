#!/usr/bin/env python3
"""GS service: sessions, permits, the T-200 ms decision and the label switch.

This is the authorising side.  Two moments matter and both are absolute:

* ``T - decision_margin`` — if the satellite's ``PREPARED(ok)`` has not arrived
  by then, the handover is cancelled (``DRAIN_CANCEL``) and the label stays;
* ``T`` — the label route is replaced, which is what makes the new satellite
  the serving one.

Nothing here waits on a message to advance time; ``TimerQueue`` holds the
absolute moments and the receive loop wakes up for them.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import subprocess
import sys
import time

try:  # package context (tests)
    from .. import logfmt, protocol, signing
    from ..transport import TimerQueue, Transport
except ImportError:  # container context: PYTHONPATH=/opt/skyseed-ut
    import logfmt
    import protocol
    import signing
    from transport import TimerQueue, Transport


class GSService:
    def __init__(self, config, transport, timers, runner=None, clock=None, log=None):
        self.config = config
        self.transport = transport
        self.timers = timers
        self._clock = clock or time.time
        self._run = runner or (lambda command: subprocess.run(command, shell=True, check=False))
        self._log_sink = log
        self.sessions: dict[str, dict] = {}
        self.handovers: dict[str, dict] = {}
        # Terminal addresses are leased, not configured: one lease per terminal,
        # kept for the whole run so a re-register after a restart is idempotent.
        self.leases: dict[str, str] = {}

    # ------------------------------------------------------------ addressing
    def address_pool(self) -> dict | None:
        return self.config.get("address_pool")

    def allocate(self, ut: str) -> str:
        """Lease one address per terminal from the pool (the UPF-side allocator).

        The first free host in ``first..last`` is handed out; a terminal that
        already holds a lease gets the same address back, which is what makes a
        retried REGISTER safe.  Without a pool this falls back to the static map
        so single-terminal scenarios keep working unchanged.
        """
        explicit = self.config.get("service_addresses", {})
        dynamic = os.environ.get("SKYSEED_DYNAMIC_ADDRESS") == "1"
        if ut in explicit and not dynamic:
            # A per-UT static address must stay inside that UT's manifest pool.
            address = explicit[ut]
            self.leases[ut] = address
            self.log("address_assigned", ut=ut, service_address=address,
                     pool="static")
            return address
        pool = self.address_pool()
        if pool is None:
            return explicit[ut]
        if ut in self.leases:
            return self.leases[ut]
        own = (self.config.get("service_pools") or {}).get(ut)
        prefix = own or pool["prefix"]
        network = ipaddress.IPv4Network(prefix, strict=False)
        first = int(pool.get("first", 10))
        last = int(pool.get("last", 250))
        held = set(self.leases.values())
        for host in network.hosts():
            if not first <= int(str(host).rsplit(".", 1)[1]) <= last:
                continue
            address = str(host)
            if address not in held:
                self.leases[ut] = address
                self.log("address_assigned", ut=ut, service_address=address,
                         pool=str(network), first=first, last=last)
                return address
        raise RuntimeError("address pool {} exhausted for {}".format(network, ut))

    # ------------------------------------------------------------------ util
    def log(self, event: str, **fields) -> None:
        ut = fields.pop("ut", None)
        handover = fields.pop("handover", None)
        detail = " ".join("{}={}".format(key, fields[key]) for key in sorted(fields))
        line = logfmt.line("gs", ut, handover, event, detail)
        if self._log_sink is None:
            print(line, flush=True)
        else:
            self._log_sink(line)

    def satellite(self, name: str) -> dict:
        return self.config["satellites"][name]

    def _send_checked(self, message: dict, address) -> bool:
        """DRAIN_NOTICE / DRAIN_CANCEL are critical: log when they cannot leave.

        A lost NOTICE means S_cur never drains (F5); a lost CANCEL means it
        drains a link that is still carrying traffic (F6).  Either way the loss
        must be visible in the log, not silent.
        """
        if self.transport.send(message, address):
            return True
        self.log("send_failed", type=message.get("type"),
                 to="{}:{}".format(address[0], address[1]))
        return False

    def _reply(self, message, message_type, payload, **kwargs):
        return protocol.build(message_type, message["ut"], payload,
                              attempt=message["attempt"], **kwargs)

    def _failure(self, message, reason: str):
        target = message.get("payload", {}).get("target_sat", "")
        return self._reply(
            message, protocol.PREPARED,
            {"sat": target, "ok": False, "reason": reason},
            handover=message.get("handover"),
        )

    # ------------------------------------------------------------ registration
    def on_register(self, message):
        ut = message["ut"]
        existing = self.sessions.get(ut)
        if existing is not None and self._clock() < existing.get("lease_expiry", 0.0):
            # A retried REGISTER must not consume a second address.
            service = existing["service_address"]
        else:
            service = self.allocate(ut)
        serving = self.config["initial_satellite"]
        satellite = self.satellite(serving)
        session_id = "s-{}-{}".format(ut, int(self._clock() * 1000))
        self.sessions[ut] = {
            "session": session_id,
            "service_address": service,
            "serving": serving,
            "label": satellite["label"],
            "lease_expiry": self._clock() + float(self.config["lease_seconds"]),
        }
        self.log("registered", ut=ut, session=session_id, serving=serving)
        payload = {
            "session": session_id,
            "service_address": service,
            "lease_seconds": self.config["lease_seconds"],
            "sat": serving,
            "label_down": satellite["label"],
        }
        candidates = (self.config.get("candidates") or {}).get(ut)
        if candidates:
            payload["candidates"] = list(candidates)
        return self._reply(message, protocol.OFFER, payload)

    def on_confirm(self, message):
        ut = message["ut"]
        session = self.sessions.get(ut)
        payload = message["payload"]
        if session is None or session["session"] != payload.get("session"):
            self.log("confirm_rejected", ut=ut, reason="unknown_session")
            return None
        session["lease_expiry"] = self._clock() + float(self.config["lease_seconds"])
        self.log("ready", ut=ut, session=session["session"])
        return self._reply(message, protocol.READY, {
            "session": session["session"],
            "lease_expiry": session["lease_expiry"],
            "sat": session["serving"],
            "label_down": session["label"],
        })

    # ---------------------------------------------------------------- handover
    def on_prepare(self, message):
        ut = message["ut"]
        payload = message["payload"]
        session = self.sessions.get(ut)

        if session is None or session["session"] != payload.get("session"):
            self.log("prepare_rejected", ut=ut, reason="unknown_session")
            return self._failure(message, "unknown_session")
        if self._clock() >= session["lease_expiry"]:
            self.log("prepare_rejected", ut=ut, reason="lease_expired")
            return self._failure(message, "lease_expired")

        target = payload.get("target_sat", "")
        if target not in self.config["satellites"]:
            self.log("prepare_rejected", ut=ut, reason="unknown_satellite", target=target)
            return self._failure(message, "unknown_satellite")
        if target == session["serving"]:
            self.log("prepare_rejected", ut=ut, reason="already_serving")
            return self._failure(message, "already_serving")

        handover = message["handover"]
        activate_at = self._clock() + float(self.config["handover_lead"])
        signature = signing.sign(self.config["key"], handover,
                                 session["service_address"], activate_at)

        # The old satellite must learn T, or it can only wait for COMPLETE.
        old = self.satellite(session["serving"])
        self._send_checked(
            protocol.build(protocol.DRAIN_NOTICE, ut, {
                "service_address": session["service_address"],
                "activate_at": activate_at,
                "grace_seconds": self.config["grace_seconds"],
                "gs_sig": signature,
            }, attempt=message["attempt"], handover=handover),
            tuple(old["control"]),
        )

        # Forward the same PREPARE with the permit attached.  The service
        # address travels too: the satellite must verify a signature over
        # (handover, service_address, activate_at), and it cannot know the
        # service address on its own.
        forwarded = protocol.build(protocol.PREPARE, ut, dict(
            payload,
            service_address=session["service_address"],
            permit={
                "gs_sig": signature,
                "activate_at": activate_at,
                "expires": activate_at + float(self.config["grace_seconds"]) + 2.0,
                "plan_version": self.config.get("plan_version", 1),
            },
        ), attempt=message["attempt"], handover=handover)
        self.transport.send(forwarded, tuple(self.satellite(target)["control"]))

        self.handovers[handover] = {
            "ut": ut,
            "target": target,
            "from": session["serving"],
            "activate_at": activate_at,
            "decided": False,
            "prepared_ok": False,
            "prepared_late": False,
        }
        margin = float(self.config["decision_margin"])
        self.timers.call_at(activate_at - margin, lambda: self.decide(handover))
        self.log("prepare_forwarded", ut=ut, handover=handover, target=target,
                 activate_at=activate_at)
        return None

    def on_prepared(self, message):
        handover = message.get("handover")
        entry = self.handovers.get(handover)
        if entry is None:
            self.log("prepared_unknown", handover=handover)
            return None
        payload = message["payload"]
        ok = bool(payload.get("ok"))

        # A PREPARED that does not name this handover's activation instant is
        # not trustworthy: the satellite may be buggy or confused.  Treat it as
        # a failure so the UT (which applies the same rule) also stays put.
        reported = payload.get("activate_at")
        if reported is None or abs(float(reported) - entry["activate_at"]) > 1e-3:
            self.log("prepared_invalid", handover=handover,
                     reported=reported, expected=entry["activate_at"])
            ok = False

        if entry["decided"]:
            # Too late to change the decision; record it for the observation log.
            entry["prepared_late"] = True
            self.log("prepared_late", handover=handover, ok=ok)
            return None
        entry["prepared_ok"] = ok
        self.log("prepared_received", handover=handover, ok=ok)
        return None

    def on_complete(self, message):
        handover = message.get("handover")
        self.log("complete", handover=handover, sat=message["payload"].get("sat"))
        return None

    def on_probe(self, message):
        """Answer the satellite's reachability probe over the labelled path."""
        return protocol.build(protocol.PROBE_ACK, message["ut"], {},
                              handover=message.get("handover"))

    # ------------------------------------------------------------ the decision
    def decide(self, handover: str) -> None:
        """Run at T - margin: commit or cancel, never both."""
        entry = self.handovers.get(handover)
        if entry is None or entry["decided"]:
            return
        entry["decided"] = True

        if entry["prepared_ok"]:
            self.timers.call_at(entry["activate_at"], lambda: self.commit(handover))
            self.log("decision_commit", handover=handover)
        else:
            self.cancel(handover, reason="prepared_missing_or_failed")

    def cancel(self, handover: str, reason: str) -> None:
        entry = self.handovers[handover]
        session = self.sessions.get(entry["ut"])
        if session is None:
            return
        old = self.satellite(entry["from"])
        signature = signing.sign(self.config["key"], handover,
                                 session["service_address"], entry["activate_at"])
        self._send_checked(
            protocol.build(protocol.DRAIN_CANCEL, entry["ut"], {
                "service_address": session["service_address"],
                "activate_at": entry["activate_at"],
                "gs_sig": signature,
            }, handover=handover),
            tuple(old["control"]),
        )
        self.log("cancelled", handover=handover, reason=reason, from_=entry["from"])

    def commit(self, handover: str) -> None:
        """Run at T: point the label at the new satellite."""
        entry = self.handovers.get(handover)
        if entry is None or not entry["prepared_ok"]:
            self.log("commit_skipped", handover=handover, reason="not_prepared")
            return
        session = self.sessions[entry["ut"]]
        target = self.satellite(entry["target"])
        self._run("ip route replace {}/32 encap mpls {} via {} dev {}".format(
            session["service_address"], target["label"], target["backbone"],
            self.config["backbone_iface"]))
        session["serving"] = entry["target"]
        session["label"] = target["label"]
        self.log("committed", handover=handover, serving=entry["target"],
                 label=target["label"], service_address=session["service_address"])

    # ------------------------------------------------------------------ entry
    def on_message(self, message):
        handler = {
            protocol.REGISTER: self.on_register,
            protocol.CONFIRM: self.on_confirm,
            protocol.PREPARE: self.on_prepare,
            protocol.PREPARED: self.on_prepared,
            protocol.COMPLETE: self.on_complete,
            protocol.PROBE: self.on_probe,
        }.get(message.get("type"))
        return handler(message) if handler else None


def main() -> int:
    parser = argparse.ArgumentParser(description="GS service for the M1 control protocol")
    parser.add_argument("--config", required=True)
    parser.add_argument("--log-file", default=None)
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as handle:
        config = json.load(handle)

    sink = open(args.log_file, "a", encoding="utf-8") if args.log_file else None

    def log_line(line: str) -> None:
        if sink is None:
            print(line, flush=True)
        else:
            sink.write(line + "\n")
            sink.flush()

    transport = Transport(("0.0.0.0", int(config["control_port"])), log=log_line)
    timers = TimerQueue()
    service = GSService(config, transport, timers, log=log_line)
    transport.serve(timers, service.on_message)


if __name__ == "__main__":
    sys.exit(main())
