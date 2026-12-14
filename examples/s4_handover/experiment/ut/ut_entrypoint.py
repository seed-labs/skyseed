#!/usr/bin/env python3
"""Container-side supervisor for a terminal (P1: image-baked, zero injection).

Started by the image entrypoint, so the container needs nothing injected at run
time: the host only bind-mounts the terminal's output directory at ``/run/ut``
and leaves data files there.

    /run/ut/agent.json      agent configuration (host writes before start)
    /run/ut/address.json    lease published by ut_client
    /run/ut/start-echo      host touches it once the attachment is ready
    /run/ut/tcp-echo.log    probe log (host reads it, no docker exec)
    /run/ut/ut-agent.log    agent stdout/stderr
"""
import os
import signal
import subprocess
import sys
import time

RUNTIME = "/opt/skyseed-ut"
CONFIG = os.environ.get("UT_CONFIG", "/run/ut/agent.json")
ADDRESS = os.environ.get("UT_ADDRESS", "/run/ut/address.json")
AGENT_LOG = os.environ.get("UT_AGENT_LOG", "/run/ut/ut-agent.log")
ECHO_LOG = os.environ.get("UT_ECHO_LOG", "/run/ut/tcp-echo.log")
CONTROL = os.environ.get("UT_ECHO_CONTROL", "/run/ut/start-echo")
HOST = os.environ.get("UT_ECHO_HOST", "")
PORT = os.environ.get("UT_ECHO_PORT", "9000")
DURATION = os.environ.get("UT_ECHO_DURATION", "3600")
INTERVAL = os.environ.get("UT_ECHO_INTERVAL", "0.1")

children = []


def spawn(command, log_path):
    stream = open(log_path, "ab")
    environment = dict(os.environ, PYTHONPATH=RUNTIME)
    process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                               env=environment)
    children.append((process, stream))
    return process


def stop(*_):
    for process, _stream in children:
        if process.poll() is None:
            process.terminate()
    for process, stream in children:
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
        stream.close()
    sys.exit(0)


def main():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    if not os.path.exists(CONFIG):
        time.sleep(3600)                       # nothing to run; stay alive for inspection
        return
    spawn(["python3", RUNTIME + "/agents/ut_client.py", "--config", CONFIG], AGENT_LOG)

    # The probe may only start once the lease exists *and* the host says the
    # attachment is ready: that is the shared-file control channel, not an exec.
    deadline = time.time() + 3600
    while time.time() < deadline:
        if os.path.exists(ADDRESS) and os.path.exists(CONTROL):
            break
        time.sleep(0.05)
    if HOST and os.path.exists(ADDRESS):
        spawn(["python3", RUNTIME + "/echo_client.py", HOST, PORT, DURATION,
               ECHO_LOG, INTERVAL], "/run/ut/tcp-echo.out")

    while True:
        time.sleep(1)
        for process, stream in children:
            if process.poll() is not None and not stream.closed:
                stream.close()


if __name__ == "__main__":
    main()
