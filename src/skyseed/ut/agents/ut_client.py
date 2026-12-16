#!/usr/bin/env python3
"""UT agent: register with the GS, then follow one handover.

Scope of M1: registration (REGISTER/OFFER/CONFIRM/READY) and a single
UT-initiated handover (PREPARE via GS, PREPARED, switch at T).  Recovery
(REBINDING) is a placeholder per the contract — this agent records it and
does not re-register.

The class is deliberately free of socket and subprocess details so the state
machine can be tested without containers; ``main`` wires it to the transport.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time

try:  # package context (tests): skyseed.ut.agents.ut_client
    from .. import logfmt, protocol
    from ..assignment import StaticZoneAssignment
    from ..geometry import LatLon, Satellite
    from ..transport import Transport
except ImportError:  # container context: PYTHONPATH=/opt/skyseed-ut
    import logfmt
    import protocol
    from assignment import StaticZoneAssignment
    from geometry import LatLon, Satellite
    from transport import Transport


class UTAgent:
    """The UT state machine.  Every side effect goes through an injected callable."""

    def __init__(self, config, transport, runner=None, schedule=None, log=None):
        self.config = config
        self.transport = transport
        self._run = runner or self._default_runner
        self._schedule = schedule or self._default_schedule
        self._log_sink = log

        self.state = "IDLE"
        self.session = None
        self.service_address = None
        self.candidates = []
        self.serving = config["default_satellite"]
        self.handover = None
        self.target = None
        self._last_send = 0.0
        self._attempt = 1
        self.lease_expiry = 0.0
        self._renew_after = 60.0
        self._last_renew = 0.0
        self._handover_seq = 0

        # Seam ①: derive the serving satellite from geometry when the build
        # supplies orbit parameters.  Without them the agent waits for the plan
        # file, which is how M1 was driven before the orbit model existed.
        self.assignment = None
        self._assignment_interval = 5.0
        self._last_assignment = 0.0
        self._had_service = True
        if config.get("orbits") and config.get("zone_point"):
            point = config["zone_point"]
            settings = config.get("assignment", {})
            self.assignment = StaticZoneAssignment(
                zones={config["zone"]: LatLon(point["lat"], point["lon"])},
                satellites=tuple(
                    Satellite(name, **params) for name, params in config["orbits"].items()),
                min_elevation_deg=float(settings.get("min_elevation_deg", 5.0)),
                hysteresis_deg=float(settings.get("hysteresis_deg", 2.0)),
            )
            self._assignment_interval = float(settings.get("interval_s", 5.0))

    # ------------------------------------------------------------------ util
    def _default_runner(self, command: str) -> None:
        subprocess.run(command, shell=True, check=False)

    def _default_schedule(self, delay: float, action) -> None:
        timer = threading.Timer(max(0.0, delay), action)
        timer.daemon = True
        timer.start()

    def log(self, event: str, **fields) -> None:
        handover = fields.pop("handover", None) or self.handover
        fields.setdefault("state", self.state)
        detail = " ".join("{}={}".format(key, fields[key]) for key in sorted(fields))
        line = logfmt.line("ut", self.config["ut_id"], handover, event, detail)
        if self._log_sink is None:
            print(line, flush=True)
        else:
            self._log_sink(line)

    def link(self, satellite: str) -> dict:
        return self.config["links"][satellite]

    def control_address(self):
        """Where registration goes: the serving satellite relays it.

        Before a lease the terminal has no route into the label path, so the
        first message must stop at the satellite (the gNB analogue).  A config
        without a per-link control address keeps the direct GS fallback.
        """
        control = self.link(self.serving).get("control")
        return tuple(control) if control else tuple(self.config["gs_control"])

    def _send(self, message: dict, address):
        return self.transport.send(message, address)

    # ------------------------------------------------------------ registration
    def register(self, attempt: int = 1) -> None:
        """Ask the GS for a session; sent over the current serving link."""
        link = self.link(self.serving)
        self._attempt = attempt
        self._last_send = time.time()
        self._send(
            protocol.build(
                protocol.REGISTER, self.config["ut_id"],
                {"zone": self.config["zone"], "access_address": link["address"]},
                attempt=attempt,
            ),
            self.control_address(),
        )
        self.state = "WAIT_OFFER"
        self.log("register_sent", attempt=attempt, serving=self.serving)

    def tick(self, now: float | None = None) -> None:
        """Housekeeping: consume a plan, renew the lease, retry registration.

        The GS may start long after the UT (measured container start-up: ~25 s),
        so a few retries are not enough.  The **same attempt** is resent, which
        makes the retry idempotent on the GS side — AttemptCache answers it with
        the original OFFER instead of allocating a second session.
        """
        self.check_plan()
        moment = time.time() if now is None else now
        self._maybe_renew(moment)
        self._maybe_assign(moment)
        if self.state not in ("WAIT_OFFER", "WAIT_READY"):
            return
        interval = float(self.config.get("retry_interval", 2.0))
        if moment - self._last_send < interval:
            return
        self._last_send = moment
        if self.state == "WAIT_OFFER":
            self.register(attempt=self._attempt)
            return
        # WAIT_READY: resend CONFIRM, same attempt and session.
        self._send(
            protocol.build(
                protocol.CONFIRM, self.config["ut_id"],
                {"session": self.session, "service_address": self.service_address},
                attempt=self._attempt,
            ),
            self.control_address(),
        )
        self.log("confirm_resent", attempt=self._attempt, session=self.session)

    def _maybe_renew(self, now: float) -> None:
        """Renew the lease at half its lifetime.

        M1 has no separate renewal message: CONFIRM doubles as one, because the
        GS extends the lease on every CONFIRM and answers with READY.  Without
        this the session silently expires after ``lease_seconds`` and the next
        PREPARE is rejected — which looks like a handover failure, not a lease
        problem.
        """
        if self.state != "ATTACHED" or not self.lease_expiry:
            return
        if now - self._last_renew < self._renew_after:
            return
        self._last_renew = now
        self._attempt += 1
        self._send(
            protocol.build(
                protocol.CONFIRM, self.config["ut_id"],
                {"session": self.session, "service_address": self.service_address},
                attempt=self._attempt,
            ),
            self.control_address(),
        )
        self.log("renew_sent", attempt=self._attempt, session=self.session)

    def _maybe_assign(self, now: float) -> None:
        """Seam ①: pick the serving satellite from elevation, then hand over.

        Periodic rather than per-packet: the orbit moves slowly and a handover
        costs a PREPARE/PREPARED round trip.  ``None`` (nothing above the mask)
        is a legal answer and means "stay where you are" — dropping the session
        because coverage dipped would be worse than keeping the last satellite.
        """
        if self.assignment is None:
            return
        # Demo switch: the scripted demo (demo_m1) needs deterministic switches,
        # while the orbit demo wants the assignment to drive them.  A flag file
        # keeps both working against the same deployment without a rebuild.
        if os.path.exists(self.config.get("assignment_off_file", "/tmp/assignment_off")):
            return
        if now - self._last_assignment < self._assignment_interval:
            return
        self._last_assignment = now
        if self.state != "ATTACHED":
            return
        target = self.assignment.serving_satellite(
            self.config["zone"], now, current=self.serving)
        if target is None:
            # Log the transition only: an uncovered window lasts tens of
            # seconds and repeating the same line every interval buries the
            # events that matter.
            if self._had_service:
                self.log("no_service", zone=self.config["zone"], current=self.serving)
                self._had_service = False
            return
        self._had_service = True
        if target == self.serving:
            return
        elevations = self.assignment.elevations(self.config["zone"], now)
        self.log("assignment_change", target=target, current=self.serving,
                 target_elevation=round(elevations[target], 1))
        self.request_handover(target, injected="assignment")

    def check_plan(self) -> None:
        """Consume a handover request written by the planner.

        M1 has no P&C service yet, so the plan arrives as a one-line file with
        the target satellite.  Reading a file keeps the trigger out of the
        control protocol: it is an input to the UT, not a message between
        agents, and the demo can produce it with a single ``docker exec``.
        """
        path = self.config.get("plan_file", "/tmp/handover_target")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                target = handle.read().strip()
        except OSError:
            return
        try:
            os.unlink(path)
        except OSError:
            pass
        if not target:
            return
        # Injection syntax, M1 only: "s2:badaddr" / "s2:badsession" let the demo
        # exercise the rollback paths without rebuilding an image.
        target, _, mode = target.partition(":")
        address = "192.168.5.5" if mode == "badaddr" else None
        session = "invalid-session" if mode == "badsession" else None
        if self.state != "ATTACHED":
            self.log("handover_rejected", reason="not_attached", target=target)
            return
        self.request_handover(target, address=address, session=session,
                              injected=mode or None)

    def _publish_address(self) -> None:
        """Tell the host-side attachment which address the GS leased.

        The attachment cannot know the address before OFFER and must not route
        the terminal's business prefix before the lease exists.  A small atomic
        file is the hand-off between the container and the host process.
        """
        path = self.config.get("address_file", "/run/ut/address.json")
        try:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            temporary = path + ".tmp"
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump({"address": self.service_address, "session": self.session,
                           "ut": self.config["ut_id"]}, handle)
            os.replace(temporary, path)
        except OSError as error:
            self.log("address_file_failed", path=path, error=str(error))

    def on_offer(self, message: dict, address) -> None:
        payload = message["payload"]
        self.session = payload["session"]
        # The terminal does not know its address before this point: the anchor GS
        # leases it (the UPF-style allocator), and the OFFER carries the result.
        self.service_address = payload["service_address"]
        print("IP assigned by GS: {}".format(self.service_address), flush=True)
        self.log("ip_assigned", by="gs", session=self.session,
                 service_address=self.service_address)
        candidates = payload.get("candidates")
        if candidates is not None:
            self.candidates = list(candidates)
            self.log("candidates_received", session=self.session,
                     candidates=",".join(self.candidates))
        # The service address lives on a dummy so it survives link changes.
        self._run("ip link add svc type dummy 2>/dev/null || true")
        self._run("ip addr replace {}/32 dev svc".format(self.service_address))
        self._run("ip link set svc up")
        self._publish_address()
        self._send(
            protocol.build(
                protocol.CONFIRM, self.config["ut_id"],
                {"session": self.session, "service_address": self.service_address},
                attempt=message["attempt"],
            ),
            address,
        )
        self._attempt = message["attempt"]
        self._last_send = time.time()
        self.state = "WAIT_READY"
        self.log("confirm_sent", session=self.session,
                 service_address=self.service_address)

    def on_ready(self, message: dict, address) -> None:
        payload = message["payload"]
        self.session = payload["session"]
        self.serving = payload.get("sat", self.serving)
        self.state = "ATTACHED"
        self.lease_expiry = float(payload.get("lease_expiry", 0.0))
        # Renew at half the lease: a PREPARE after expiry would be rejected by
        # the GS, which looks exactly like a handover failure.
        now = time.time()
        self._renew_after = max(1.0, (self.lease_expiry - now) / 2.0)
        self._last_renew = now
        self.log("attached", session=self.session, serving=self.serving,
                 lease_expiry=self.lease_expiry)

    # --------------------------------------------------------------- handover
    def request_handover(self, target: str, attempt: int = 1, *,
                         address: str | None = None, session: str | None = None,
                         injected: str | None = None) -> None:
        """Send PREPARE over the *old* link; the GS signs and forwards it.

        The new link's address travels in the payload because the GS (not the
        UT) is what S_new sees as the source.  ``address``/``session`` exist for
        fault injection: M1 verifies the rollback paths by sending a deliberately
        wrong field and checking that nothing switches.
        """
        if self.state != "ATTACHED":
            self.log("handover_rejected", reason="not_attached", state=self.state)
            return
        link = self.link(target)
        self.handover = "h-{}-{}".format(self.config["ut_id"], int(time.time() * 1000))
        self._handover_seq += 1
        self.target = target
        sent = self._send(
            protocol.build(
                protocol.PREPARE, self.config["ut_id"],
                {"session": session or self.session, "target_sat": target,
                 "ut_access_address": address or link["address"]},
                attempt=attempt, handover=self.handover,
            ),
            tuple(self.config["gs_control"]),
        )
        if sent is False:
            self.state = "ATTACHED"
            self.log("send_failed", type="PREPARE", target=target)
            return
        self.state = "PREPARING"
        self.log("prepare_sent", handover=self.handover, target=target,
                 ut_access_address=address or link["address"], injected=injected)
        # F2: if no usable PREPARED arrives, give up and stay on S_cur.  Without
        # this the terminal sticks in PREPARING forever whenever the reply is
        # lost — e.g. a PREPARE carrying a wrong ut_access_address makes the
        # satellite answer an address nobody owns.
        sequence = self._handover_seq
        self._schedule(float(self.config.get("prepare_timeout", 2.0)),
                       lambda: self._prepare_timeout(sequence))

    def _prepare_timeout(self, sequence: int) -> None:
        if self.state != "PREPARING" or sequence != self._handover_seq:
            return
        self.log("prepare_timeout", handover=self.handover,
                 timeout=self.config.get("prepare_timeout", 2.0))
        self.state = "ATTACHED"
        self.handover = None
        self.target = None

    def on_prepared(self, message: dict, address) -> None:
        payload = message["payload"]
        handover = message.get("handover")
        if handover and self.handover and handover != self.handover:
            self.log("prepared_ignored", reason="unknown_handover", got=handover)
            return

        if not payload.get("ok", False):
            self.state = "ATTACHED"
            self.log("handover_failed", handover=handover,
                     reason=payload.get("reason", "unspecified"))
            self.handover = None
            self.target = None
            return

        # A PREPARED without T is not a usable permit.  Switching on it would
        # create the reverse black hole: the GS treats the same malformed
        # message as a failure (F2), keeps its label on the old satellite and
        # cancels the drain, while the UT would already be on the new one.
        # Stay put, let the GS cancel, and keep the session on S_cur.
        if payload.get("activate_at") is None:
            self.state = "ATTACHED"
            self.log("prepared_invalid", reason="missing_activate_at",
                     handover=handover)
            self.handover = None
            self.target = None
            return
        activate_at = float(payload["activate_at"])
        self.state = "READY_TO_SWITCH"
        delay = activate_at - time.time()
        if delay <= 0:
            # T has already passed: the GS may have switched its label already.
            # Waiting would leave the UT on the old satellite while downlink
            # traffic is pointed at the new one — a black hole.  Switch now and
            # record that the permit arrived late.
            self.log("late_activate", handover=handover,
                     late_by=round(-delay, 3), target=payload.get("sat", self.target))
            self.switch()
            return
        self.log("prepared", handover=handover, target=payload.get("sat", self.target),
                 activate_at=activate_at)
        # T is an absolute moment shared by all three sides; we only wait.
        self._schedule(delay, self.switch)

    def switch(self) -> None:
        """At T: point the default route at the new satellite.  One command."""
        if self.state != "READY_TO_SWITCH" or not self.target:
            self.log("switch_skipped", reason="not_ready", state=self.state)
            return
        link = self.link(self.target)
        self._run("ip route replace default via {} dev {} src {}".format(
            link["gateway"], link["iface"], self.service_address))
        self.serving = self.target
        self.state = "ATTACHED"
        self.log("switched", handover=self.handover, serving=self.serving,
                 gateway=link["gateway"], iface=link["iface"])
        self.handover = None
        self.target = None

    # ------------------------------------------------------------------ entry
    def on_message(self, message: dict, address) -> None:
        handler = {
            protocol.OFFER: self.on_offer,
            protocol.READY: self.on_ready,
            protocol.PREPARED: self.on_prepared,
        }.get(message.get("type"))
        if handler is not None:
            handler(message, address)


def main() -> int:
    parser = argparse.ArgumentParser(description="UT agent for the M1 control protocol")
    parser.add_argument("--config", required=True, help="path to the agent config JSON")
    parser.add_argument("--log-file", default=None,
                        help="write JSONL events here instead of stdout (e.g. /tmp/ut.jsonl)")
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as handle:
        config = json.load(handle)

    # The mounted agent directory is read-only; any log file goes to /tmp or
    # to stdout (captured by docker logs).
    sink = None
    if args.log_file:
        sink = open(args.log_file, "a", encoding="utf-8")

    def log_line(line: str) -> None:
        if sink is None:
            print(line, flush=True)
        else:
            sink.write(line + "\n")
            sink.flush()

    transport = Transport(("0.0.0.0", int(config["control_port"])), log=log_line)
    agent = UTAgent(config, transport, log=log_line)
    agent.register()
    while True:
        agent.tick()
        received = transport.receive(timeout=1.0)
        if received is None:
            continue
        message, address = received
        transport.handle(message, address, lambda msg: agent.on_message(msg, address) or None)


if __name__ == "__main__":
    sys.exit(main())
