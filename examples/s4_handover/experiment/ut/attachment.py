"""Example-only UT attachment: a stable IP address behind changing label egresses.

Original IP packets use the real GZ/MPLS plan. This adapter follows adopted pop rules,
not future geometric assignments. It is not a general UT mobility protocol.
"""
import errno
from datetime import datetime, timedelta
from ipaddress import IPv4Address, ip_network
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid

from skyseed import load_plans
from skyseed.runner.instruction_executor import _setns
from skyseed.runner.netlink import RouteSocket, _attr, _text, _u32

# P1: when set, nothing is copied or executed into the terminal container at
# run time; the image already carries the supervisor and the probe.
ZERO_INJECT = os.environ.get("SKYSEED_UT_ZERO_INJECT") == "1"
UT_IMAGE = os.environ.get("SKYSEED_UT_IMAGE", "")


class EdgeSocket(RouteSocket):
    """Add the example access interface to the existing BPF injection table."""
    def __init__(self, interface="ssut"):
        super().__init__()
        self.interface = interface

    def ingress(self, destination, *, delete=False):
        payload = struct.pack("=BBBBBBBBI", socket.AF_INET, 32, 0, 0, 0, 0, 0, 1, 0)
        payload += _attr(1, IPv4Address(destination).packed) + _text(3, self.interface)
        payload += _u32(6, 1) + _u32(15, 0x5353) + _attr(21, bytes([252]))
        self.request(33 if delete else 32, payload, flags=0 if delete else 0x600)


def ut_container_argv(name, ut_id, image, output, echo_host):
    """docker run argv for one terminal container (image content only)."""
    return [
        "docker", "run", "-d", "--init", "--name", name,
        "--label", "skyseed.example=s4-handover", "--network", "none", "--cap-add", "NET_ADMIN",
        "--label", "org.seedsecuritylabs.seedemu.meta.nodename={}".format(ut_id),
        "--label", "org.seedsecuritylabs.seedemu.meta.displayname=UT \u00b7 {}".format(ut_id),
        "--label", "org.seedsecuritylabs.seedemu.meta.role=Host",
        "--label", "org.seedsecuritylabs.seedemu.meta.asn=150",
        "--sysctl", "net.ipv4.conf.all.rp_filter=0",
        "--mount", "type=bind,source={},target=/run/ut".format(output),
        "--env", "UT_CONFIG=/run/ut/agent.json",
        "--env", "UT_ECHO_HOST={}".format(echo_host),
        "--entrypoint", "python3", image, "/opt/skyseed-ut/ut_entrypoint.py"]


def helper_attach(socket_path, config, timeout=300.0):
    """Send one attachment to the persistent host helper, wait for "ready"."""
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(timeout)
    try:
        connection.connect(socket_path)
        stream = connection.makefile("rwb")
        stream.write((json.dumps({"op": "attach", "config": config}) + "\n").encode())
        stream.flush()
        reply = json.loads(stream.readline())
        stream.close()
    finally:
        connection.close()
    return reply


class TerminalAttachment:
    """Parent owns the UT container and one observer/attachment process."""
    def __init__(self, scene, deployment, plans, output, *, ground_stations=None, repetition=None,
                 agent_config=None, initial_node=None, ut_pool_prefix=None,
                 extra_ground_ips=(), address_timeout=120.0, runtime_bundle=None,
                 zone=None, ut_id="ut", interface=None, access_base=None,
                 execution_file=None, zone_schedule=None, schedule_origin_file=None,
                 precreated=None, containers=None):
        self.scene, self.deployment, self.plans = scene, deployment, plans
        self.output = Path(output).resolve()
        self.grounds = ground_stations
        self.repetition = repetition
        self.agent_config = None if agent_config is None else Path(agent_config)
        self.runtime_bundle = None if runtime_bundle is None else Path(runtime_bundle)
        self.initial_node = initial_node
        self.ut_pool_prefix = ut_pool_prefix
        self.ut_id = ut_id
        self.zone = zone
        self.zone_schedule = list(zone_schedule or ())
        self.schedule_origin_file = schedule_origin_file
        self.interface = interface or ("ssut" if ut_id == "ut" else "ssut" + ut_id[-1])
        self.access_network = ip_network(access_base or "169.254.254.0/30")
        self.extra_ground_ips = tuple(extra_ground_ips)
        self.address_timeout = float(address_timeout)
        self.execution_file = (Path(execution_file).resolve() if execution_file is not None
                               else self.output / "execution.jsonl")
        self.name = "skyseed-ut-" + uuid.uuid4().hex[:10]
        self.precreated = precreated
        # One `docker compose ps` + `docker inspect` of the whole deployment
        # costs seconds; run_multi computes it once and passes it in.
        self.container_map = containers
        self.process = None
        self.container = None
        self.diagnostics = None

    def __enter__(self):
        experiment = self.scene.data["experiment"]
        zone = self.zone or experiment["zone"]
        grounds = tuple(self.grounds) if self.grounds is not None else (experiment["ground_station"],)
        ground = grounds[0]
        terminal_prefix = self.ut_pool_prefix or experiment.get("ut_pool")
        targets, changes = {}, {}
        serving_nodes = set()
        first_route = True
        plans = load_plans(self.plans) if self.repetition is None else self.repetition.iterate(cycles=2)
        for plan in plans:
            targets.update((node["node_id"], node) for node in plan.targets["nodes"])
            if plan.stream != "route":
                continue
            operations = plan.operations
            if first_route:
                operations = (*plan.initial_operations, *plan.context_operations, *operations)
                first_route = False
            for operation in operations:
                for instruction in operation.instructions:
                    value = instruction.parameters
                    key = operation.timestamp.isoformat() + "|" + operation.target
                    changed = None
                    terminal = value["destination"] == ("endpoint", zone)
                    if terminal_prefix:
                        # The leased address is not known at planning time, so
                        # the plan classifies the whole terminal pool by prefix.
                        terminal = terminal or value["destination"] == ("prefix", terminal_prefix)
                    if terminal:
                        if value["match"][0] == "label":
                            changed = value["kind"] != "withdraw" and value["action"] == "pop_deliver"
                            if value["action"] == "pop_deliver":
                                serving_nodes.add(operation.target)
                    # Keep a position for every instruction: a later same-time
                    # batch is adopted only when its own receipt arrives.
                    changes.setdefault(key, []).append(changed)
        # A retained local label may change from pop to swap at handover.
        # That replacement also removes this node's local delivery permission.
        changes = {key: value for key, value in changes.items() if key.split("|", 1)[1] in serving_nodes}
        if not serving_nodes:
            print(f"UT zone {zone}: no serving satellite in saved plans; UT will remain unattached.", flush=True)
        initial_node = self.initial_node
        if initial_node is None and serving_nodes:
            initial_node = sorted(serving_nodes)[0]
        # Deployed GS can be absent from plans when they have no satellite links.
        if self.container_map is not None:
            containers = self.container_map
        else:
            containers = {}
            for container in self.deployment.containers().values():
                identity = container["Config"]["Labels"].get("org.seedsecuritylabs.seedemu.meta.skyseed.scene_id")
                if identity is not None:
                    containers[identity] = container
        image = UT_IMAGE or containers[ground]["Config"]["Image"]
        try:
            if ZERO_INJECT and self.precreated is not None:
                # run_multi created the terminal container in parallel and left
                # its configuration in the mounted directory before it started.
                self.container, pid = self.precreated
            else:
                if ZERO_INJECT:
                    # Everything the container runs comes from the image; the host
                    # only mounts the terminal directory and leaves data files there.
                    if self.agent_config is not None:
                        shutil.copyfile(self.agent_config, self.output / "agent.json")
                    command = ut_container_argv(self.name, self.ut_id, image, str(self.output),
                                                next(iter(self.extra_ground_ips), ""))
                else:
                    command = [
                        "docker", "run", "-d", "--init", "--name", self.name,
                        "--label", "skyseed.example=s4-handover", "--network", "none",
                        "--cap-add", "NET_ADMIN",
                        "--label", "org.seedsecuritylabs.seedemu.meta.nodename={}".format(self.ut_id),
                        "--label", "org.seedsecuritylabs.seedemu.meta.displayname=UT \u00b7 {}".format(self.ut_id),
                        "--label", "org.seedsecuritylabs.seedemu.meta.role=Host",
                        "--label", "org.seedsecuritylabs.seedemu.meta.asn=150",
                        "--sysctl", "net.ipv4.conf.all.rp_filter=0",
                        "--entrypoint", "sleep", image, "infinity"]
                self.container = subprocess.run(command, check=True, capture_output=True,
                                                text=True).stdout.strip()
                pid = int(subprocess.run(
                    ["docker", "inspect", "-f", "{{.State.Pid}}", self.container],
                    check=True, capture_output=True, text=True).stdout.strip())
            relevant = {key.split("|", 1)[1] for key in changes} | set(grounds)
            if initial_node is not None:
                relevant.add(initial_node)
            ground_ips = {node: targets[node]["identity_address"].split("/")[0]
                          for node in grounds if node in targets}
            for index, address in enumerate(self.extra_ground_ips):
                ground_ips["extra-{}".format(index)] = address
            config = {"zone": zone,
                      "ut_id": self.ut_id,
                      "interface": self.interface,
                      "access_base": str(self.access_network),
                      "ut_address": None,
                      "ut_pool_prefix": terminal_prefix,
                      "initial_node": initial_node,
                      "ut_pid": pid, "changes": changes, "ut_container": self.name,
                      "ground_ips": ground_ips,
                      "containers": {node: containers[node]["Name"].lstrip("/") for node in relevant},
                      "period_seconds": None if self.repetition is None else self.repetition.seconds,
                      "start_time": None if self.repetition is None else self.repetition.start.isoformat(),
                      "nodes": {node: containers[node]["State"]["Pid"]
                                for node in (serving_nodes | ({initial_node} if initial_node else set()))},
                      "address_file": "/proc/{}/root/run/ut/address.json".format(pid),
                      "address_timeout": self.address_timeout,
                      "execution_file": str(self.execution_file),
                      "zone_schedule": self.zone_schedule,
                      "schedule_origin_file": (str(self.schedule_origin_file)
                                                 if self.schedule_origin_file else None),
                      "zone_replay": os.environ.get("SKYSEED_ZONE_SCHEDULE_REPLAY") == "1",
                      "output": str(self.output)}
            path = self.output / "terminal.json"
            path.write_text(json.dumps(config, indent=2) + "\n")
            helper_socket = os.environ.get("SKYSEED_HELPER_SOCKET", "")
            if ZERO_INJECT and helper_socket:
                # One persistent helper serves every terminal: identical netlink
                # work, but no helper container per UT.
                reply = helper_attach(helper_socket, config)
                if not reply.get("ready"):
                    raise RuntimeError("persistent helper rejected {}: {}".format(
                        self.ut_id, reply.get("error")))
                return self
            self.diagnostics = (self.output / "terminal-helper.log").open("w")
            command = ["docker", "run", "--rm", "-i", "--privileged", "--pid", "host", "--network", "host",
                       "--name", self.name + "-helper", "--label", "skyseed.example=s4-handover",
                       "--mount", "type=bind,source=/,target=/host,readonly",
                       "--mount", f"type=bind,source={self.output},target=/host{self.output}",
                       "--entrypoint", "/usr/sbin/chroot", image, "/host", sys.executable,
                       str(Path(__file__).resolve()), str(path)]
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=self.diagnostics, text=True, start_new_session=True)
            # The helper creates the initial access veth and then waits for the
            # lease.  The agent can only start once that veth exists.
            if self.agent_config is not None and not ZERO_INJECT:
                self._start_agent()
            if self.process.stdout.readline().strip() != "ready":
                raise RuntimeError(f"terminal preparation failed: {self.output / 'terminal-helper.log'}")
        except BaseException as error:
            try:
                self.close(cancel=True)
            except BaseException as cleanup:
                error.add_note(f"terminal cleanup also failed: {cleanup}")
            raise
        return self

    def _start_agent(self) -> None:
        if self.runtime_bundle is not None:
            subprocess.run(["docker", "exec", self.name, "mkdir", "-p",
                            "/opt/skyseed-ut/agents"], check=True)
            subprocess.run(["docker", "cp", str(self.runtime_bundle),
                            f"{self.name}:/tmp/skyseed-ut.tgz"], check=True)
            subprocess.run(["docker", "exec", self.name, "tar", "-xzf",
                            "/tmp/skyseed-ut.tgz", "-C", "/opt/skyseed-ut"], check=True)
        subprocess.run(["docker", "exec", self.name, "mkdir", "-p", "/etc/ut"], check=True)
        subprocess.run(["docker", "cp", str(self.agent_config), f"{self.name}:/etc/ut/agent.json"],
                       check=True)
        command = ("PYTHONPATH=/opt/skyseed-ut python3 /opt/skyseed-ut/agents/ut_client.py "
                   "--config /etc/ut/agent.json > /var/log/ut-agent.log 2>&1")
        subprocess.run(["docker", "exec", "-d", self.name, "sh", "-c", command], check=True)

    def close(self, *, cancel=False):
        if self.process is not None:
            if cancel and self.process.poll() is None:
                subprocess.run(["docker", "kill", "--signal", "TERM", self.name + "-helper"], check=True)
            status = self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
            self.process = None
        else:
            status = 0
        if self.container is not None:
            subprocess.run(["docker", "stop", self.container], check=True, capture_output=True)
            subprocess.run(["docker", "rm", self.container], check=True, capture_output=True)
            self.container = None
        if self.diagnostics:
            self.diagnostics.close()
        if status and not cancel:
            raise RuntimeError(f"terminal attachment failed ({status}); inspect {self.output / 'terminal-helper.log'}")

    def __exit__(self, kind, error, traceback):
        try:
            self.close(cancel=error is not None)
        except BaseException as cleanup:
            if error is None:
                raise
            error.add_note(f"terminal cleanup also failed: {cleanup}")


class Attachment:
    def __init__(self, config):
        self.config = config
        self.changes = config["changes"]
        self.zone_schedule = list(config.get("zone_schedule") or ())
        self.schedule_origin_file = config.get("schedule_origin_file")
        self.change_positions = {}
        self.output = Path(config["output"])
        self.interface = config.get("interface", "ssut")
        self.access = ip_network(config.get("access_base", "169.254.254.0/30"))
        self.sat_address = str(self.access.network_address + 1)
        self.link_address = str(self.access.network_address + 2)
        suffix = int(self.access.network_address) & 0xFF
        self.sat_mac = "02:53:00:00:{:02x}:01".format(suffix)
        self.ut_mac = "02:53:00:00:{:02x}:02".format(suffix)
        self.original = os.open("/proc/self/ns/net", os.O_RDONLY)
        self.nodes = {}
        self.current = None
        self.previous = None
        self.generation = 0
        self.detach_after = None
        self.ut_address = config.get("ut_address")
        self.star_index = self.ut_index = None
        self.stopped = False
        self.log = (self.output / "attachment.jsonl").open("x")
        signal.signal(signal.SIGTERM, self.stop)
        for node, pid in {**config["nodes"], "ut": config["ut_pid"]}.items():
            namespace = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY)
            _setns(namespace)
            channel = EdgeSocket(self.interface)
            _setns(self.original)
            self.nodes[node] = {"namespace": namespace, "socket": channel}

    def stop(self, *_):
        self.stopped = True

    def record(self, kind, **values):
        self.log.write(json.dumps({"kind": kind, "monotonic": time.monotonic(), **values}) + "\n")
        self.log.flush()

    def prepare(self):
        terminal = self.config.get("ut_address")
        self.ut_address = terminal
        for identity, node in self.nodes.items():
            channel = node["socket"]
            if identity == "ut":
                channel.create_dummy("ssutidentity")
                index = channel.link_index("ssutidentity")
                node["identity"] = index
                channel.set_link(index, up=True)
                if terminal:
                    channel.address(index, terminal + "/32")
                    for address in self.config["ground_ips"].values():
                        channel.route(address + "/32", protocol=252)
            elif terminal:
                # Before attachment (or after detach), do not fall through to
                # an unrelated default route for the terminal's address.
                channel.route(terminal + "/32", protocol=252)
        (self.output / "attachment-state.json").write_text(json.dumps({"node": None}) + "\n")
        self.record("prepared", zone=self.config["zone"], ut_address=terminal)
        # The initial access veth must exist before the UT agent starts: the
        # first REGISTER has no business address and cannot use a label path.
        initial = self.config.get("initial_node")
        if initial is not None:
            self.attach(initial, activated=True)

    def _await_address(self):
        path = self.config.get("address_file")
        if not path:
            raise RuntimeError("dynamic UT address requested without an address_file")
        deadline = time.monotonic() + float(self.config.get("address_timeout", 45.0))
        last = None
        while time.monotonic() < deadline:
            try:
                payload = json.loads(Path(path).read_text())
                address = str(IPv4Address(payload["address"]))
            except (OSError, ValueError, KeyError) as error:
                last = error
                time.sleep(0.2)
                continue
            self.ut_address = address
            self.record("address_leased", ut_address=address, source="ut_client")
            return
        raise RuntimeError(f"UT did not publish an address in time ({path}): {last}")

    def _configure_address(self):
        address = self.ut_address
        if not address or self.current is None:
            return
        ut = self.nodes["ut"]
        try:
            ut["socket"].address(ut["identity"], address + "/32", delete=True, exclusive=True)
        except OSError:
            pass
        ut["socket"].address(ut["identity"], address + "/32", exclusive=True)
        self._address_routes(self.current)

    def _address_routes(self, node):
        address = self.ut_address
        if not address:
            return
        ut, satellite = self.nodes["ut"], self.nodes[node]
        ut["socket"].route("0.0.0.0/0", index=self.ut_index, gateway=self.sat_address,
                           source=address, protocol=252)
        satellite["socket"].route(address + "/32", index=self.star_index,
                                  gateway=self.link_address, protocol=252)
        for target in self.config["ground_ips"].values():
            satellite["socket"].ingress(target)
            ut["socket"].route(target + "/32", index=self.ut_index,
                               gateway=self.sat_address, source=address, protocol=252)

    def _delayed_detach(self):
        if self.detach_after is not None and time.monotonic() >= self.detach_after:
            if self.current is not None:
                self.attach(None, activated=False, force=True)

    def _retire(self, previous):
        if previous is None:
            return
        old = self.nodes[previous]["socket"]
        for address in self.config["ground_ips"].values():
            try:
                old.ingress(address, delete=True)
            except OSError:
                pass
        try:
            old.delete_link(old.link_index(self.interface))
        except OSError:
            pass
        if self.ut_address:
            old.route(self.ut_address + "/32", protocol=252)
        self.previous = None

    def attach(self, node, *, activated, force=False):
        if node == self.current:
            return
        if node is None and self.current is not None and not force:
            if self.detach_after is None:
                self.detach_after = time.monotonic() + 5.0
                self.record("WAITING_RECONNECT", current=self.current, deadline=self.detach_after)
                threading.Timer(5.0, self._delayed_detach).start()
            return
        if node is not None:
            self.detach_after = None
        if self.previous is not None:
            self._retire(self.previous)
        previous = self.current
        ut = self.nodes["ut"]
        if node is not None:
            channel = self.nodes[node]["socket"]
            # Make-before-break: the new access veth is created and addressed
            # while the old route still carries traffic.  The UT route is then
            # replaced in one netlink operation, and the old veth is retired
            # only after the return-route watcher has moved the GS next hop.
            self.generation += 1
            peer_name = "{}{}".format(self.interface, self.generation)
            channel.create_veth(self.interface, peer_name, ut["namespace"])
            star_index = channel.link_index(self.interface)
            ut_index = ut["socket"].link_index(peer_name)
            self.star_index, self.ut_index = star_index, ut_index
            for owner, index, address, mac, peer, peer_mac in (
                (channel, star_index, "{}/{}".format(self.sat_address, self.access.prefixlen),
                 self.sat_mac, self.link_address, self.ut_mac),
                (ut["socket"], ut_index, "{}/{}".format(self.link_address, self.access.prefixlen),
                 self.ut_mac, self.sat_address, self.sat_mac),
            ):
                owner.set_link(index, mac=mac, up=True)
                owner.local_ingress_ipv4(index)
                owner.address(index, address)
                owner.neighbour(index, peer, peer_mac)
            ut["socket"].route("0.0.0.0/0", index=ut_index, gateway=self.sat_address,
                               protocol=252)
            self.current = node
            if self.ut_address:
                self._address_routes(node)
        else:
            self.current = None
        if previous is not None:
            self.previous = previous
            threading.Timer(1.0, self._retire, args=(previous,)).start()
        self.record("attachment", previous=previous, node=node, route_activated=activated)
        state_file = self.output / "attachment-state.tmp"
        state_file.write_text(json.dumps({"node": node}))
        state_file.replace(self.output / "attachment-state.json")

    def adopted_service(self, event, active):
        newest = None
        for adoption in event["adoptions"]:
            for node in adoption["nodes"]:
                scheduled = adoption["scheduled"]
                timestamp = datetime.fromisoformat(scheduled)
                period = self.config.get("period_seconds")
                if period is not None:
                    start = datetime.fromisoformat(self.config["start_time"])
                    cycle = int((timestamp - start).total_seconds() // period)
                    if cycle > 1:
                        timestamp -= timedelta(seconds=(cycle - 1) * period)
                key = timestamp.isoformat() + "|" + node
                if key not in self.changes:
                    continue
                previous, position = self.change_positions.get(node, (None, 0))
                if previous != scheduled:
                    position = 0
                count = adoption["instruction_counts"][node]
                changes = self.changes[key][position:position + count]
                if len(changes) != count:
                    raise ValueError(f"UT receipt exceeds planned instruction count: {key}")
                self.change_positions[node] = (scheduled, position + count)
                for change in changes:
                    if change is True:
                        active.add(node)
                        newest = node
                    elif change is False:
                        active.discard(node)
                        if newest == node:
                            newest = None
        if newest is not None:
            return newest
        if self.current in active:
            return self.current
        if self.current is not None:
            # Make-before-break: a route batch may withdraw the old serving
            # rule before the next batch carries the new one.  Keep the old
            # access state; the new state can be added in parallel later.
            self.record("WAITING_RECONNECT", current=self.current, active=sorted(active))
            return self.current
        return next(iter(sorted(active)), None)

    def follow(self):
        if self.config.get("zone_replay") and self.zone_schedule:
            if not self.ut_address:
                self._await_address()
                self._configure_address()
            return self._follow_schedule()
        # The UT agent is already running and retrying REGISTER; the Runner
        # establishes the bootstrap feeder when the clock starts.  Wait for the
        # lease here, before moving any terminal route.
        if not self.ut_address:
            self._await_address()
            self._configure_address()
        active = set()
        self.record("watching")
        path = Path(self.config.get("execution_file",
                                    self.output / "execution.jsonl"))
        # Binary and unbuffered: TextIO's tell() includes read-ahead, which on
        # the /mnt/d bind mount can point past the writer's current EOF and park
        # the attachment for tens of seconds.  Manual byte positions stay exact.
        with path.open("rb") as stream:
            position = 0
            while not self.stopped:
                try:
                    stream.seek(position)
                    line = stream.readline()
                except OSError:
                    # Some bind mounts report ENODATA while the writer is
                    # between append and flush; this is not a failed run.
                    time.sleep(.02)
                    continue
                if not line.endswith(b"\n"):
                    # The writer may still be appending this receipt.
                    time.sleep(.01)
                    continue
                position += len(line)
                event = json.loads(line)
                if event["kind"] == "route":
                    chosen = self.adopted_service(event, active)
                    self.attach(chosen, activated=event["activated"])
                elif event["kind"] in ("drained", "stopped"):
                    self.stopped = event["kind"] == "stopped"
                    break

    def _wait_route_ready(self, target, *, timeout=2.0):
        path = Path(self.config["execution_file"])
        deadline = time.monotonic() + timeout
        offset = getattr(self, "_ready_offset", 0)
        while time.monotonic() < deadline:
            try:
                data = path.read_bytes()
            except OSError:
                data = b""
            if len(data) > offset:
                chunk = data[offset:].decode(errors="ignore")
                offset = len(data)
                for line in chunk.splitlines():
                    if not line.endswith("}"):
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("kind") != "route":
                        continue
                    for adoption in event.get("adoptions", ()):
                        if target in adoption.get("nodes", ()):
                            self._ready_offset = offset
                            return True
            self._ready_offset = offset
            time.sleep(0.02)
        self.record("schedule_readiness_timeout", node=target, timeout_s=timeout)
        return False

    def _schedule_origin(self):
        path = self.schedule_origin_file
        if not path:
            return time.monotonic()
        deadline = time.monotonic() + 300.0
        while time.monotonic() < deadline:
            try:
                payload = json.loads(Path(path).read_text())
                return float(payload["origin"])
            except (OSError, ValueError, KeyError):
                time.sleep(0.02)
        raise RuntimeError("schedule origin was not published: " + path)

    def _follow_schedule(self):
        """Replay the shared zone schedule from one host-provided origin."""
        origin = self._schedule_origin()
        events = sorted(self.zone_schedule, key=lambda item: (item["seconds"], item["node"]))
        self.record("schedule_replay", events=len(events),
                    zone=self.config.get("zone"),
                    origin=origin)
        elapsed = time.monotonic() - origin
        past = [event for event in events if float(event["seconds"]) <= elapsed]
        future = [event for event in events if float(event["seconds"]) > elapsed]
        if past:
            target = past[-1]["node"]
            if target != self.current and self._wait_route_ready(target):
                self.attach(target, activated=True)
                self.record("schedule_catchup", node=target,
                            scheduled_s=past[-1]["seconds"])
        for event in future:
            delay = float(event["seconds"]) - (time.monotonic() - origin)
            if delay > 0:
                time.sleep(delay)
            target = event["node"]
            if target == self.current:
                continue
            if not self._wait_route_ready(target):
                continue
            self.attach(target, activated=True)
            self.record("schedule_attach", node=target,
                        scheduled_s=event["seconds"],
                        actual_s=round(time.monotonic() - origin, 3))

    def close(self):
        if getattr(self, 'previous', None) is not None:
            try:
                self._retire(self.previous)
            except OSError:
                pass
        errors = []

        def remove(operation, *args, **kwargs):
            try:
                operation(*args, **kwargs)
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ESRCH, errno.ENODEV):
                    errors.append(error)

        # Preparation or attachment can stop between any two operations. Each
        # owned resource is removed independently, including a partial veth.
        for identity, node in self.nodes.items():
            channel = node["socket"]
            if identity != "ut":
                for address in self.config["ground_ips"].values():
                    remove(channel.ingress, address, delete=True)
                try:
                    edge = channel.link_index(self.interface)
                except OSError as error:
                    if error.errno != errno.ENODEV:
                        errors.append(error)
                else:
                    remove(channel.delete_link, edge)
            addresses = self.config["ground_ips"].values() if identity == "ut" else (
                (self.ut_address,) if self.ut_address else ())
            for address in addresses:
                remove(channel.route, address + "/32", protocol=252, delete=True)
            if "identity" in node:
                remove(channel.delete_link, node["identity"])
            channel.close()
            os.close(node["namespace"])
        self.record("cleanup", previous=self.current, errors=[str(error) for error in errors])
        os.close(self.original)
        self.log.close()
        if errors:
            raise ExceptionGroup("UT attachment cleanup failed", errors)


if __name__ == "__main__":
    configuration = Path(sys.argv[1])
    attachment = Attachment(json.loads(configuration.read_text()))
    try:
        attachment.prepare()
        print("ready", flush=True)
        attachment.follow()
    except BaseException as error:
        attachment.stopped = True
        try:
            attachment.close()
        except BaseException as cleanup:
            error.add_note(f"UT attachment cleanup also failed: {cleanup}")
        raise
    else:
        attachment.close()
