#!/usr/bin/env python3
"""Persistent TCP echo probe.

One line per observation, written as JSONL.  ``sequence`` only increases; a
handover that briefly drops packets shows up as ``timeout`` records and a
reconnect, not as a reset sequence or a silent gap.
"""
import errno
import json
import socket
import sys
import time

HOST = sys.argv[1]
PORT = int(sys.argv[2])
DURATION = float(sys.argv[3])
LOG = sys.argv[4]
INTERVAL = float(sys.argv[5]) if len(sys.argv) > 5 else 0.1

started = time.time()
sequence = 0
accepted = 0
timeouts = 0
consecutive = 0
maximum = 0
reconnects = 0
first_connection = True
socket_object = None
stream = None


def record(kind, **fields):
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"kind": kind, "monotonic": time.monotonic(), **fields},
                                sort_keys=True) + "\n")


def close():
    global socket_object, stream
    if stream is not None:
        try:
            stream.close()
        except OSError:
            pass
    if socket_object is not None:
        try:
            socket_object.close()
        except OSError:
            pass
    stream = None
    socket_object = None


def connect():
    global socket_object, stream, reconnects, first_connection
    socket_object = socket.create_connection((HOST, PORT), timeout=2.0)
    socket_object.settimeout(0.5)
    stream = socket_object.makefile("rwb", buffering=0)
    if not first_connection:
        reconnects += 1
    first_connection = False
    record("connected", local=list(socket_object.getsockname()),
           peer=list(socket_object.getpeername()), reconnects=reconnects)


record("start", host=HOST, port=PORT, duration=DURATION)
next_send = time.time()
while time.time() - started < DURATION:
    sequence += 1
    try:
        if socket_object is None:
            connect()
        sent = time.monotonic()
        stream.write("{}\n".format(sequence).encode())
        reply = stream.readline()
        if not reply:
            raise OSError("peer closed")
        value = int(reply.strip())
        if value != sequence:
            record("mismatch", sequence=sequence, reply=value)
            close()
            continue
        accepted += 1
        consecutive = 0
        record("echo", sequence=sequence, rtt_s=round(time.monotonic() - sent, 6))
    except socket.timeout:
        timeouts += 1
        consecutive += 1
        maximum = max(maximum, consecutive)
        record("timeout", sequence=sequence, consecutive=consecutive)
    except OSError as error:
        # A handover can briefly make the data path unreachable while the
        # same TCP socket remains valid.  Do not tear down the connection
        # for a transient routing error; only a real reset is a reconnect.
        if error.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH,
                           errno.EINVAL, errno.EAGAIN, errno.ETIMEDOUT):
            record("path_down", sequence=sequence, error=str(error))
            time.sleep(0.05)
        else:
            record("reconnect", sequence=sequence, error=str(error))
            close()
            time.sleep(0.1)
    now = time.time()
    next_send += INTERVAL
    if next_send > now:
        time.sleep(next_send - now)
    else:
        next_send = now

close()
record("summary", sequence=sequence, accepted=accepted, timeouts=timeouts,
       max_consecutive_timeouts=maximum, reconnects=reconnects,
       duration_s=round(time.time() - started, 3))
print("echo summary: seq={} accepted={} timeouts={} max_consecutive={} reconnects={}".format(
    sequence, accepted, timeouts, maximum, reconnects), flush=True)
