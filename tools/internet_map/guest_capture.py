"""Read packets from one experiment's network namespaces using the guest's libpcap."""
import ctypes as C
import fcntl
from functools import lru_cache
import json
import os
from pathlib import Path
import queue
import re
import resource
import select
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

SLL2 = 276  # Linux cooked v2 includes the namespace-local interface index.
PCAP_FILE = struct.Struct("<IHHIIII").pack(0xA1B2C3D4, 2, 4, 0, 0, 65535, SLL2)
RECORD = struct.Struct("<IIII")


class Header(C.Structure):
    _fields_ = [("sec", C.c_long), ("usec", C.c_long), ("captured", C.c_uint32), ("length", C.c_uint32)]


class Program(C.Structure):
    _fields_ = [("length", C.c_uint), ("instructions", C.c_void_p)]


class Pcap:
    def __init__(self):
        lib = C.CDLL("libpcap.so.0.8")
        ptr, integer, string = C.c_void_p, C.c_int, C.c_char_p
        for name, result, args in [
            ("create", ptr, [string, string]), ("geterr", string, [ptr]),
            ("set_snaplen", integer, [ptr, integer]), ("set_buffer_size", integer, [ptr, integer]),
            ("set_timeout", integer, [ptr, integer]), ("activate", integer, [ptr]),
            ("set_datalink", integer, [ptr, integer]), ("setnonblock", integer, [ptr, integer, string]),
            ("compile", integer, [ptr, C.POINTER(Program), string, integer, C.c_uint32]),
            ("setfilter", integer, [ptr, C.POINTER(Program)]), ("freecode", None, [C.POINTER(Program)]),
            ("get_selectable_fd", integer, [ptr]), ("close", None, [ptr]),
            ("next_ex", integer, [ptr, C.POINTER(C.POINTER(Header)), C.POINTER(ptr)]),
        ]:
            fn = getattr(lib, "pcap_" + name)
            fn.restype, fn.argtypes = result, args
            setattr(self, name, fn)

    def check(self, handle, result):
        if result < 0:
            raise RuntimeError(self.geterr(handle).decode(errors="replace"))
        return result

    def open(self, expression, program):
        error = C.create_string_buffer(256)
        h = self.create(b"any", error)
        if not h:
            raise RuntimeError(error.value.decode(errors="replace"))
        try:
            self.check(h, self.set_snaplen(h, 65535))
            self.check(h, self.set_buffer_size(h, 131072))
            self.check(h, self.set_timeout(h, 25))
            self.check(h, self.activate(h))
            self.check(h, self.set_datalink(h, SLL2))
            self.check(h, self.setnonblock(h, 1, error))
            if not program.instructions:
                self.check(h, self.compile(h, C.byref(program), expression.encode(), 1, 0xffffffff))
            self.check(h, self.setfilter(h, C.byref(program)))
            return h, self.check(h, self.get_selectable_fd(h))
        except BaseException:
            self.close(h)
            raise


def emit(**message):
    print(json.dumps(message, separators=(",", ":")), flush=True)


def capture(folder, expression):
    nodes = list(json.loads((folder / "nodes.json").read_text()).values())
    terminal = folder / "ut-node.json"
    if terminal.exists():
        nodes.append(json.loads(terminal.read_text()))
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    needed = 4 * len(nodes) + 128
    if needed > soft:
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(needed, hard), hard))

    stop = threading.Event()
    def disconnected():
        sys.stdin.buffer.read()
        stop.set()
    threading.Thread(target=disconnected, daemon=True).start()
    api = Pcap()
    worker_count = min(16, len(nodes))
    groups = [nodes[i::worker_count] for i in range(worker_count)]
    opened = [[] for _ in groups]
    original = os.open("/proc/self/ns/net", os.O_RDONLY)
    def attach(i):
        program = Program()
        try:
            for node in groups[i]:
                if stop.is_set():
                    break
                pid = int(node["pid"])
                ns = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY)
                try:
                    if node["id"] not in Path(f"/proc/{pid}/cgroup").read_text():
                        raise RuntimeError(f"Container identity changed for {node['name']}")
                    os.setns(ns, 0)
                    h, fd = api.open(expression, program)
                    opened[i].append((h, fd, node["id"]))
                finally:
                    os.close(ns)
        except BaseException:
            stop.set()
            raise
        finally:
            os.setns(original, 0)
            if program.instructions:
                api.freecode(C.byref(program))

    def detach(group):
        for h, _, _ in group:
            api.close(h)

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        try:
            jobs = [pool.submit(attach, i) for i in range(worker_count)]
            for job in jobs:
                job.result()
            if stop.is_set():
                return
            handles = {fd: (h, node) for group in opened for h, fd, node in group}
            with select.epoll() as poll:
                for fd in handles:
                    poll.register(fd, select.EPOLLIN)
                emit(ready=len(handles))
                stream_packets(api, poll, handles, stop)
        finally:
            stop.set()
            for job in jobs:
                if not job.done():
                    try:
                        job.result()
                    except Exception:
                        pass
            list(pool.map(detach, opened))
            os.close(original)


def stream_packets(api, poll, handles, stop):
    # One tcpdump decoder per guest receives SLL2 records from every selected namespace.
    @lru_cache(maxsize=16384)
    def interface_name(fd, index):
        # Query the capture socket's namespace, even when the decoder runs in the guest namespace.
        try:
            request = struct.pack("16si20x", b"", index)
            return fcntl.ioctl(fd, 0x8910, request)[:16].split(b"\0", 1)[0].decode()  # SIOCGIFNAME
        except OSError:
            return ""

    with subprocess.Popen(["tcpdump", "-l", "-nne", "-tt", "--number", "-r", "-"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr) as decoder:
        metadata = queue.Queue()
        def forward():
            last = None
            for line in decoder.stdout:
                text = line.decode(errors="replace").rstrip()
                match = re.match(r"^\s*(\d+)\s+(\d+)\.(\d+)\s+(.*)$", text)
                if match:
                    last, index, name, direction = metadata.get()
                    stamp = time.strftime("%H:%M:%S", time.gmtime(int(match[2]))) + "." + match[3]
                    decoded = re.sub(r"^(?:ifindex \d+|\S+)\s+(?:In|Out|B|M|P)\s+", "", match[4])
                    prefix = f"{name} {direction} " if name else ""
                    if not decoded.startswith("ifindex "):
                        prefix += f"ifindex {index} "
                    text = f"{stamp} {prefix}{decoded}"
                if last:
                    emit(source=last, data=text + "\n")
        def reader():
            try:
                forward()
            finally:
                stop.set()
        output = threading.Thread(target=reader, daemon=True)
        output.start()
        header, data = C.POINTER(Header)(), C.c_void_p()
        try:
            decoder.stdin.write(PCAP_FILE)
            decoder.stdin.flush()
            while not stop.is_set():
                received = False
                for fd, _ in poll.poll(.25, 128):
                    h, node = handles[fd]
                    for _ in range(64):
                        result = api.check(h, api.next_ex(h, C.byref(header), C.byref(data)))
                        if result == 0:
                            break
                        record = header.contents
                        payload = C.string_at(data, record.captured)
                        index, = struct.unpack_from("!I", payload, 4)
                        direction = "Out" if payload[10] == 4 else "In"
                        metadata.put((node, index, interface_name(fd, index), direction))
                        decoder.stdin.write(RECORD.pack(record.sec, record.usec, record.captured, record.length))
                        decoder.stdin.write(payload)
                        received = True
                if received:
                    decoder.stdin.flush()
        finally:
            decoder.stdin.close()
            decoder.wait(timeout=5)
            output.join(timeout=2)


if __name__ == "__main__":
    try:
        capture(Path(sys.argv[1]), json.loads(sys.stdin.buffer.readline())["filter"])
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    except Exception as exc:
        emit(error=str(exc))
        sys.exit(1)
