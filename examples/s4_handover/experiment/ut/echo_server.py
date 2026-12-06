#!/usr/bin/env python3
"""TCP echo server used as the ground-side observation point.

It deliberately logs the peer address of every accepted connection: if the GS
really masquerades the terminal pool, this log must never contain 192.0.2.x.
"""
import socket
import sys
import threading
import time

HOST = "0.0.0.0"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9000
LOG = sys.argv[2] if len(sys.argv) > 2 else "/var/log/echo-server.log"


def record(kind, **fields):
    line = {"kind": kind, "wall": time.time(), **fields}
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(__import__("json").dumps(line, sort_keys=True) + "\n")


def handle(connection, peer):
    with connection:
        while True:
            data = connection.recv(4096)
            if not data:
                return
            connection.sendall(data)


server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind((HOST, PORT))
server.listen(32)
record("listening", port=PORT)
while True:
    connection, peer = server.accept()
    record("accepted", peer="{}:{}".format(*peer))
    threading.Thread(target=handle, args=(connection, peer), daemon=True).start()
