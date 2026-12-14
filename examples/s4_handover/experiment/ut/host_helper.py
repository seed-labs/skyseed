#!/usr/bin/env python3
"""Persistent host-side attachment helper (P1).

The current pipeline starts one privileged helper *container* per terminal
(`attachment.py` at the bottom, invoked through `docker run --rm ... chroot`).
That container start is the dominant per-UT cost.  This helper is started once
per experiment and serves every terminal over a unix socket:

    parent                                   helper (privileged, --pid host)
    ------                                   -------------------------------
    {"op":"attach","config":{...}}  --->     Attachment(config).prepare()
                                    <---     {"ut":"ut7","ready":true,"ms":..}
    {"op":"shutdown"}               --->     close every attachment, exit

It reuses `experiment.ut.attachment.Attachment` unchanged, so the netlink work
(veth into the UT namespace, addresses, routes, neighbour entries) is identical
to the per-UT helper; only the packaging changes.
"""
import json
import os
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve()
ROOT = HERE.parents[4]                      # .../examples/s4_handover/experiment/ut/x.py -> repo
for candidate in (ROOT, ROOT / "src", ROOT / "examples" / "s4_handover"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from experiment.ut.attachment import Attachment  # noqa: E402


class Helper:
    def __init__(self):
        self.attachments = {}
        self.lock = threading.Lock()

    def attach(self, config):
        ut = config.get("ut_id", "ut")
        started = time.monotonic()
        try:
            attachment = Attachment(config)
            attachment.prepare()
        except BaseException as error:                      # report, do not kill the helper
            return {"ut": ut, "ready": False,
                    "error": "{}: {}".format(type(error).__name__, error),
                    "trace": traceback.format_exc()[-2000:]}
        with self.lock:
            self.attachments[ut] = attachment
        # The per-UT helper used to call follow() after printing "ready"; the
        # persistent helper must keep doing it or handovers stop switching the
        # terminal's access veth.
        thread = threading.Thread(target=self._follow, args=(ut, attachment), daemon=True)
        thread.start()
        return {"ut": ut, "ready": True,
                "ms": round((time.monotonic() - started) * 1000.0, 3)}

    @staticmethod
    def _follow(ut, attachment):
        try:
            attachment.follow()
        except BaseException:
            traceback.print_exc()

    def close(self, ut=None):
        with self.lock:
            targets = [ut] if ut else list(self.attachments)
        for name in targets:
            attachment = self.attachments.pop(name, None)
            if attachment is None:
                continue
            attachment.stopped = True
            try:
                attachment.close()
            except BaseException:
                traceback.print_exc()


def main():
    socket_path = sys.argv[sys.argv.index("--socket") + 1]
    helper = Helper()
    path = Path(socket_path)
    if path.exists():
        path.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    os.chmod(str(path), 0o777)
    server.listen(8)
    print("helper ready", flush=True)
    # The parent opens one short-lived connection per attachment, so the helper
    # must keep accepting until it is told to shut down; a single accept() would
    # die on the first client's EOF.
    stopping = False
    while not stopping:
        connection, _ = server.accept()
        with connection:
            stream = connection.makefile("rwb")
            for line in stream:
                try:
                    request = json.loads(line)
                except ValueError:
                    continue
                op = request.get("op")
                if op == "attach":
                    reply = helper.attach(request["config"])
                elif op == "close":
                    helper.close(request.get("ut"))
                    reply = {"closed": request.get("ut")}
                elif op == "shutdown":
                    helper.close()
                    reply = {"shutdown": True}
                    stream.write((json.dumps(reply) + "\n").encode())
                    stream.flush()
                    stopping = True
                    break
                else:
                    reply = {"error": "unknown op {}".format(op)}
                stream.write((json.dumps(reply) + "\n").encode())
                stream.flush()
    server.close()
    if path.exists():
        path.unlink()
    print("helper done", flush=True)


if __name__ == "__main__":
    main()
