"""Private JSON-lines protocol used by one persistent privileged process."""
import base64
import json
import resource
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import sys
import time
import traceback

from pathlib import Path
import subprocess
import uuid


class CommandChannel:
    def __init__(self, image, backend, program, diagnostics):
        self.name = "skyseed-runner-" + uuid.uuid4().hex[:12]
        path = Path(diagnostics)
        command = ["docker", "run", "--rm", "-i", "--privileged", "--pid", "host", "--network", "host",
                   "--mount", "type=bind,source=/,target=/host,readonly", "--name", self.name,
                   "--label", "skyseed.runner=" + self.name,
                   "--env", f"PYTHONPATH={Path(__file__).resolve().parents[2]}",
                   "--entrypoint", "/usr/sbin/chroot", image,
                   "/host", sys.executable, "-m", "skyseed.runner.execution_process"]
        self.link_stream = None
        for attempt in range(3):
            self.diagnostics = path.open("a" if attempt else "w")
            offset = self.diagnostics.tell()
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=self.diagnostics, text=True, bufsize=1, start_new_session=True)
            try:
                payload = dict(backend=backend, program=base64.b64encode(program).decode() if program else None)
                if backend == "bpf":
                    # Both interpreters see the host filesystem. Only this process
                    # and its privileged helper can enter the private directory.
                    with TemporaryDirectory(dir="/tmp", prefix="skyseed-link-") as directory:
                        with socket.socket(socket.AF_UNIX) as listener:
                            address = str(Path(directory) / "channel")
                            listener.bind(address)
                            listener.listen(1)
                            self.request("open", **payload, link_socket=address)
                            connection, _ = listener.accept()
                            with connection:
                                self.link_stream = connection.makefile("rw", encoding="utf-8")
                else:
                    self.request("open", **payload)
                return
            except BaseException as error:
                try:
                    self.close()
                except BaseException as cleanup:
                    error.add_note(f"helper cleanup also failed: {cleanup}")
                with path.open() as log:
                    log.seek(offset)
                    failed_scope = "timeout waiting for systemd to create" in log.read().lower()
                if not failed_scope or attempt == 2 or not isinstance(error, Exception):
                    raise
                # This error occurs before the interpreter ever opens a namespace.
                # Docker normally auto-removes the failed run. Remove a created
                # instance only if it still has our unique ownership label.
                result = subprocess.run(["docker", "inspect", "--format",
                    '{{.State.Status}} {{index .Config.Labels "skyseed.runner"}}', self.name],
                    text=True, capture_output=True)
                if result.returncode == 0:
                    if result.stdout.strip() != "created " + self.name:
                        raise
                    subprocess.run(["docker", "rm", self.name], check=True, capture_output=True)
                elif "no such" not in result.stderr.lower():
                    raise
                time.sleep(1 + attempt)

    def request(self, command, **parameters):
        reader, writer = self.process.stdout, self.process.stdin
        if self.link_stream is not None and command in {"apply", "apply_updates", "withdraw_together"}:
            reader = writer = self.link_stream
        writer.write(json.dumps({"command": command, **parameters}, separators=(",", ":")) + "\n")
        writer.flush()
        line = reader.readline()
        if not line:
            raise RuntimeError(f"Runner helper exited; inspect {self.diagnostics.name}")
        response = json.loads(line)
        if "error" in response:
            raise RuntimeError(response["error"])
        return response

    def close(self):
        try:
            if self.link_stream is not None:
                self.link_stream.close()
                self.link_stream = None
            if self.process.poll() is None:
                self.request("close")
        finally:
            try:
                self.process.stdin.close()
            finally:
                self.process.wait()
                self.process.stdout.close()
                self.diagnostics.close()


def _apply(network, request):
    if request["command"] == "apply":
        network.apply(request["instructions"])
        return None
    if request["command"] == "withdraw_together":
        network.withdraw_together(request["owner"], request["groups"])
        return None
    if request["command"] != "apply_updates":
        raise ValueError("unexpected link command " + request["command"])
    receipts = []
    for group in request["groups"]:
        begin = time.monotonic()
        if receipts and begin >= request["until"]:
            break
        try:
            network.apply(group)
        except Exception:
            return {"receipts": receipts, "error": traceback.format_exc()}
        receipts.append((begin, time.monotonic()))
    return {"receipts": receipts}


def _link_commands(connection, network):
    with connection, connection.makefile("rw", encoding="utf-8") as stream:
        for line in stream:
            try:
                request = json.loads(line)
                started = time.monotonic()
                result = _apply(network, request)
                response = {"result": result, "started": started, "completed": time.monotonic()}
            except Exception:
                response = {"error": traceback.format_exc()}
            print(json.dumps(response, separators=(",", ":")), file=stream, flush=True)


def main():
    from .instruction_executor import InstructionExecutor

    # Retained namespaces, sockets, programs and version maps need more than
    # Docker's small default soft limit. Use this process's granted hard limit;
    # no host or daemon configuration is changed.
    _soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    network = None
    link_worker = None
    jobs = {}

    def advance(job):
        try:
            next(jobs[job])
            return {"done": False}
        except StopIteration as done:
            del jobs[job]
            return {"done": True, "value": done.value}

    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                command = request["command"]
                result = None
                started = time.monotonic()
                if command == "open":
                    program = base64.b64decode(request["program"]) if request.get("program") else None
                    network = InstructionExecutor(request["backend"], program)
                    if "link_socket" in request:
                        connection = socket.socket(socket.AF_UNIX)
                        connection.connect(request["link_socket"])
                        link_worker = Thread(target=_link_commands, args=(connection, network), name="skyseed-link-rpc")
                        link_worker.start()
                elif command == "nodes":
                    network.add_nodes(request["targets"])
                elif command == "prefixes":
                    network.inject_prefixes(request["prefixes"], request.get("nodes"))
                elif command in {"apply", "apply_updates", "withdraw_together"}:
                    result = _apply(network, request)
                elif command == "prepare":
                    jobs[request["job"]] = network.labels.prepare(request["instructions"])
                elif command == "prepare_node":
                    jobs[request["job"]] = network.labels.prepare_node(request["node"], request["instructions"])
                elif command == "node_slice":
                    result = []
                    for item in request["jobs"]:
                        job = item["job"]
                        if "node" in item:
                            jobs[job] = network.labels.prepare_node(item["node"], item["instructions"])
                        progress = advance(job)
                        if progress["done"]:
                            progress["completed"] = time.monotonic()
                        result.append(progress)
                elif command == "generation":
                    jobs[request["job"]] = network.labels.generation(request["updates"])
                elif command == "reclaim":
                    jobs[request["job"]] = network.labels.reclaim(request["generation"])
                elif command == "step":
                    result = advance(request["job"])
                elif command == "publish":
                    result = network.publish(request["generation"])
                elif command == "close":
                    if link_worker is not None:
                        link_worker.join()
                    network.close()
                    network = None
                else:
                    raise ValueError(f"unknown Runner command {command}")
                response = {"result": result, "started": started, "completed": time.monotonic()}
            except Exception:
                response = {"error": traceback.format_exc()}
            print(json.dumps(response, separators=(",", ":")), flush=True)
            if command == "close":
                break
    finally:
        if link_worker is not None:
            link_worker.join()
        if network is not None:
            network.close()


if __name__ == "__main__":
    main()
