#!/usr/bin/env python3
"""Satellite agent: candidate preparation on one side, draining on the other.

State is **per UT**, never per satellite: one satellite can be the serving side
for a UT in one zone while preparing for a UT in another.  ``units[ut_id]``
holds role, state and the handover in flight; ``cancelled[ut_id]`` holds the
DRAIN_NOTICE that arrived after their DRAIN_CANCEL.

Delivery is one MPLS pop route, nothing else (measured, see the contract §2.6):
``ip -f mpls route replace <label> via inet <ut_access> dev <iface>``.
The probe towards the UT uses ``ping -I <iface>`` so the routing table is never
touched during prepare.
"""

from __future__ import annotations

import argparse
import json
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

PACKET_LOSS_MARKERS = ("100% packet loss", "100% loss")


class SatelliteAgent:
    def __init__(self, config, transport, timers, runner=None, prober=None,
                 traffic=None, clock=None, log=None):
        self.config = config
        self.transport = transport
        self.timers = timers
        self._clock = clock or time.time
        self._run = runner or (lambda command: subprocess.run(command, shell=True, check=False))
        self._probe_ut = prober or self._default_probe_ut
        self._bytes = traffic or self._default_bytes
        self._log_sink = log
        # Per-UT state.  Never a single global state.
        self.units: dict[str, dict] = {}
        # Per-UT list of cancelled handovers, so a late DRAIN_NOTICE is ignored.
        self.cancelled: dict[str, dict[str, float]] = {}
        # Control-plane relay (the RRC-signalling analogue): a terminal without a
        # service address reaches its anchor through the satellite it is attached
        # to, so the satellite remembers where to hand the answer back.
        self.relay_targets: dict[str, tuple] = {}

    # --------------------------------------------------------------- helpers
    def log(self, event: str, **fields) -> None:
        ut = fields.pop("ut", None)
        handover = fields.pop("handover", None)
        detail = " ".join("{}={}".format(key, fields[key]) for key in sorted(fields))
        line = logfmt.line("sat-" + self.config["sat_id"], ut, handover, event, detail)
        if self._log_sink is None:
            print(line, flush=True)
        else:
            self._log_sink(line)

    def unit(self, ut: str) -> dict:
        return self.units.setdefault(ut, {
            "role": None, "state": "IDLE", "handover": None,
            "iface": None, "ut_address": None, "label": None,
            "activate_at": None, "rx": None, "drain_epoch": 0,
        })

    def iface_for(self, address: str) -> str | None:
        """Pick the access link whose subnet contains ``address``."""
        octets = address.split(".")
        if len(octets) != 4:
            return None
        prefix = ".".join(octets[:3]) + "."
        for iface, network in self.config["access"].items():
            if network.startswith(prefix):
                return iface
        return None

    def _default_probe_ut(self, iface: str, address: str) -> bool:
        result = subprocess.run(
            ["ping", "-I", iface, "-c", "2", "-W", "1", address],
            capture_output=True, text=True, check=False,
        )
        return result.returncode == 0 and not any(
            marker in result.stdout for marker in PACKET_LOSS_MARKERS)

    def _default_bytes(self, iface: str) -> int:
        try:
            with open("/sys/class/net/{}/statistics/rx_bytes".format(iface)) as handle:
                return int(handle.read().strip())
        except OSError:
            return 0

    def _delivery_command(self, label: int, address: str, iface: str) -> str:
        return "ip -f mpls route replace {} via inet {} dev {}".format(label, address, iface)

    # ----------------------------------------------------------------- probes
    def probe_gs(self, handover: str) -> bool:
        """UDP PROBE / PROBE_ACK over the labelled path towards the GS."""
        self.transport.send(
            protocol.build(protocol.PROBE, "probe", {}, handover=handover),
            tuple(self.config["gs_control"]),
        )
        deadline = self._clock() + float(self.config.get("probe_timeout", 0.3))
        while self._clock() < deadline:
            received = self.transport.receive(timeout=max(0.0, deadline - self._clock()))
            if received is None:
                break
            message, _address = received
            if message.get("type") == protocol.PROBE_ACK and message.get("handover") == handover:
                return True
        return False

    # ---------------------------------------------------------------- prepare
    def on_prepare(self, message):
        ut = message["ut"]
        payload = message["payload"]
        handover = message["handover"]
        permit = payload.get("permit") or {}
        service_address = payload.get("service_address", "")
        activate_at = float(permit.get("activate_at", 0.0))

        def fail(reason: str):
            self.log("prepare_failed", ut=ut, handover=handover, reason=reason)
            for address in (self._ut_control(payload), self.gs_for(ut)):
                if address:
                    self._send_checked(
                        self._prepared(ut, handover, False, reason=reason), address)
            return None

        if not signing.verify(self.config["key"], handover, service_address,
                              activate_at, permit.get("gs_sig", "")):
            return fail("signature_invalid")
        if self._clock() >= float(permit.get("expires", 0.0)):
            return fail("permit_expired")

        address = payload.get("ut_access_address", "")
        iface = self.iface_for(address)
        if iface is None:
            return fail("address_not_local")

        label = self.label_for(ut)
        self._run(self._delivery_command(label, address, iface))

        gs_ok = self.probe_gs(handover)
        ut_ok = self._probe_ut(iface, address)
        if not (gs_ok and ut_ok):
            self._run("ip -f mpls route del {}".format(label))
            return fail("probe_failed" if ut_ok else "ut_unreachable" if gs_ok else "gs_unreachable")

        unit = self.unit(ut)
        unit.update({"role": "candidate", "state": "PREPARED_WAIT_T",
                     "handover": handover, "iface": iface, "ut_address": address,
                     "label": label, "activate_at": activate_at})
        self.timers.call_at(activate_at, lambda: self._activate(ut, handover))
        self.log("prepared", ut=ut, handover=handover, iface=iface,
                 ut_address=address, label=label, activate_at=activate_at)

        reply = self._prepared(ut, handover, True, activate_at,
                               self.config.get("addresses", {}).get(iface, ""))
        for target in (self._ut_control(payload), self.gs_for(ut)):
            if target:
                self._send_checked(reply, target)
        return None

    def _send_checked(self, message: dict, address) -> None:
        """PREPARED is critical: a lost one leaves the UT guessing until F2."""
        if not self.transport.send(message, address):
            self.log("send_failed", type=message.get("type"),
                     to="{}:{}".format(address[0], address[1]))

    def _prepared(self, ut: str, handover: str, ok: bool, activate_at: float = 0.0,
                  access_address: str = "", reason: str = "") -> dict:
        payload = {"sat": self.config["sat_id"], "ok": ok,
                   "activate_at": float(activate_at)}
        if access_address:
            payload["access_address"] = access_address
        if reason:
            payload["reason"] = reason
        return protocol.build(protocol.PREPARED, ut, payload, handover=handover)

    def label_for(self, ut: str) -> int:
        """This terminal's downlink label, as allocated by *its* anchor."""
        labels = self.config.get("labels") or {}
        return int(labels.get(ut, self.config["label"]))

    def gs_for(self, ut: str) -> tuple:
        """The anchor that owns ``ut``; one satellite may serve several."""
        by_ut = self.config.get("gs_by_ut") or {}
        return tuple(by_ut.get(ut) or self.config["gs_control"])

    def _ut_control(self, payload: dict):
        address = payload.get("ut_access_address")
        if not address:
            return None
        return (address, int(self.config.get("ut_control_port", 9101)))

    def _activate(self, ut: str, handover: str) -> None:
        unit = self.units.get(ut)
        if unit is None or unit["handover"] != handover:
            return
        unit["role"] = "serving"
        unit["state"] = "SERVING"
        self.log("active", ut=ut, handover=handover)

    # ------------------------------------------------------------------ drain
    def on_drain_notice(self, message):
        ut = message["ut"]
        payload = message["payload"]
        handover = message["handover"]
        activate_at = float(payload["activate_at"])

        if not signing.verify(self.config["key"], handover,
                              payload.get("service_address", ""), activate_at,
                              payload.get("gs_sig", "")):
            self.log("drain_rejected", ut=ut, handover=handover, reason="signature_invalid")
            return None

        if handover in self.cancelled.get(ut, {}):
            self.log("drain_ignored", ut=ut, handover=handover, reason="cancelled")
            return None

        unit = self.unit(ut)
        if unit["role"] is None:
            unit.update({"role": "serving", "state": "SERVING", "iface": None})
        unit["state"] = "DRAINING"
        unit["handover"] = handover
        unit["drain_epoch"] = unit.get("drain_epoch", 0) + 1
        epoch = unit["drain_epoch"]
        unit["rx"] = self._bytes(unit["iface"]) if unit["iface"] else 0

        grace = float(payload.get("grace_seconds", self.config["grace_seconds"]))
        self.timers.call_at(activate_at + grace, lambda: self._finish_drain(ut, handover, epoch))
        self.log("draining", ut=ut, handover=handover, until=activate_at + grace)
        return None

    def on_drain_cancel(self, message):
        ut = message["ut"]
        payload = message["payload"]
        handover = message["handover"]
        activate_at = float(payload.get("activate_at", 0.0))

        if not signing.verify(self.config["key"], handover,
                              payload.get("service_address", ""), activate_at,
                              payload.get("gs_sig", "")):
            self.log("cancel_rejected", ut=ut, handover=handover, reason="signature_invalid")
            return None

        ttl = float(self.config.get("cancelled_ttl", 120))
        self.cancelled.setdefault(ut, {})[handover] = self._clock() + ttl

        unit = self.units.get(ut)
        if unit is not None and unit["state"] == "DRAINING":
            unit["state"] = "SERVING"
            unit["drain_epoch"] = unit.get("drain_epoch", 0) + 1   # stale timer becomes a no-op
            self.log("drain_cancelled", ut=ut, handover=handover)
        else:
            self.log("cancel_remembered", ut=ut, handover=handover)
        return None

    def _finish_drain(self, ut: str, handover: str, epoch: int) -> None:
        unit = self.units.get(ut)
        if unit is None or unit["state"] != "DRAINING" or unit.get("drain_epoch") != epoch:
            return
        received = (self._bytes(unit["iface"]) if unit["iface"] else 0) - (unit.get("rx") or 0)
        if received > 0:
            # The label never moved: keeping the delivery beats a black hole.
            unit["state"] = "SERVING"
            self.log("drain_kept_traffic_present", ut=ut, handover=handover, bytes=received)
            return
        if unit["label"] is not None:
            self._run("ip -f mpls route del {}".format(unit["label"]))
        unit["state"] = "RELEASED"
        unit["role"] = None
        unit["handover"] = None
        self.log("released", ut=ut, handover=handover)

    # ------------------------------------------------------------------ entry
    def on_message(self, message):
        handler = {
            # Control-plane relay: registration happens before any business
            # address exists, so it travels through the serving satellite.
            protocol.REGISTER: self.on_relay_uplink,
            protocol.CONFIRM: self.on_relay_uplink,
            protocol.OFFER: self.on_relay_downlink,
            protocol.READY: self.on_relay_downlink,
            protocol.PREPARE: self.on_prepare,
            protocol.PREPARED: None,
            protocol.DRAIN_NOTICE: self.on_drain_notice,
            protocol.DRAIN_CANCEL: self.on_drain_cancel,
            protocol.COMPLETE: self.on_complete,
            protocol.PROBE: self.on_probe,
        }.get(message.get("type"))
        return handler(message) if handler else None

    # ------------------------------------------------------- control relay
    def on_relay_uplink(self, message):
        """Terminal -> anchor, over the backbone.

        The access address rides in the message because the terminal has no
        service address yet, and this satellite is the only node that sees it.
        """
        ut = message["ut"]
        address = (message.get("payload") or {}).get("access_address")
        if address:
            self.relay_targets[ut] = (address, int(self.config.get("ut_control_port", 9101)))
        else:
            self.log("relay_no_route", ut=ut, type=message.get("type"), reason="no_access_address")
        target = self.gs_for(ut)
        self.log("relay_uplink", ut=ut, type=message.get("type"),
                 to="{}:{}".format(target[0], target[1]))
        self.transport.send(message, target)
        return None

    def on_relay_downlink(self, message):
        """Anchor -> terminal, back over the access link."""
        ut = message["ut"]
        target = self.relay_targets.get(ut)
        if target is None:
            self.log("relay_downlink_dropped", ut=ut, type=message.get("type"),
                     reason="unknown_terminal")
            return None
        self.log("relay_downlink", ut=ut, type=message.get("type"),
                 to="{}:{}".format(target[0], target[1]))
        self.transport.send(message, target)
        return None

    def on_probe(self, message):
        return protocol.build(protocol.PROBE_ACK, message["ut"], {},
                              handover=message.get("handover"))

    def on_complete(self, message):
        self.log("complete", ut=message["ut"], handover=message.get("handover"))
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Satellite agent for the M1 control protocol")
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
    agent = SatelliteAgent(config, transport, timers, log=log_line)
    # Known M1 limitation, stated at startup so it is not a surprise later.
    log_line(json.dumps({"event": "started", "sat": config["sat_id"],
                         "cancelled_list": "in-memory"}, sort_keys=True))
    # Relay messages carry no synchronous reply: REGISTER/CONFIRM are answered
    # later by the anchor, OFFER/READY are already the answer.  The transport's
    # attempt cache would remember "no reply" and silently drop the retry after
    # a failed forward (e.g. the feeder link has not come up yet).  The anchor
    # already de-duplicates the terminal's attempts, so relay them every time.
    relay_types = {protocol.REGISTER, protocol.CONFIRM, protocol.OFFER, protocol.READY}
    while True:
        received = transport.receive(timeout=timers.next_delay())
        if received is not None:
            message, address = received
            if message.get("type") in relay_types:
                agent.on_message(message)
            else:
                transport.handle(message, address, agent.on_message)
        timers.run_due()


if __name__ == "__main__":
    sys.exit(main())
