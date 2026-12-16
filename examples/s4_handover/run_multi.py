"""Config-driven multi-UT S5 run.

Reads ``agents/manifest.json`` produced by simu.py.  Every UT gets its own
control veth, data mesh, echo server and TCP probe; the 204-node deployment and
the planned handovers are shared.
"""
from contextlib import ExitStack, nullcontext
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

from skyseed import Scene, Deployment, Runner, load_plans
from experiment.console import RunConsole
from experiment.ut import TerminalAttachment
from run import (SCENE_ID_LABEL, SCRIPTS, _docker, runtime_bundle, start_node_agents,
                 sync_runtime)

ZERO_INJECT = os.environ.get("SKYSEED_UT_ZERO_INJECT") == "1"
SLASH32 = os.environ.get("SKYSEED_ADDRESS_MODE") == "slash32"
UT_IMAGE = os.environ.get("SKYSEED_UT_IMAGE", "")


def start_persistent_helper(run_output):
    """One privileged helper container for the whole run (zero-injection mode)."""
    if not ZERO_INJECT:
        return None
    Path(run_output).mkdir(parents=True, exist_ok=True)
    socket_path = str(Path(run_output) / "helper.sock")
    name = "skyseed-attach-helper"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    image = UT_IMAGE or "skyseed-ut:latest"
    command = ["docker", "run", "-i", "--privileged", "--pid", "host", "--network", "host",
               "--name", name,
               "--mount", "type=bind,source=/,target=/host,readonly",
               "--mount", "type=bind,source={},target=/host{}".format(run_output, run_output),
               "--entrypoint", "/usr/sbin/chroot", image, "/host", sys.executable,
               str(Path(__file__).resolve().parent / "experiment" / "ut" / "host_helper.py"),
               "--socket", socket_path]
    log_path = Path(run_output) / "helper-container.log"
    stream = open(log_path, "w")
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream,
                               stderr=subprocess.STDOUT, text=True)
    deadline = time.time() + 60
    while time.time() < deadline:
        if Path(socket_path).exists():
            break
        if process.poll() is not None:
            raise RuntimeError("persistent helper exited: " + log_path.read_text()[-2000:])
        time.sleep(0.05)
    else:
        raise RuntimeError("persistent helper never published {}: {}".format(
            socket_path, log_path.read_text()[-2000:]))
    os.environ["SKYSEED_HELPER_SOCKET"] = socket_path
    print("Persistent attachment helper", socket_path, flush=True)
    return {"process": process, "name": name, "socket": socket_path}


def stop_persistent_helper(helper):
    if not helper:
        return
    try:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(30)
        connection.connect(helper["socket"])
        stream = connection.makefile("rwb")
        stream.write(b'{"op": "shutdown"}\n')
        stream.flush()
        stream.readline()
        stream.close()
        connection.close()
    except OSError:
        pass
    try:
        helper["process"].wait(timeout=60)
    except subprocess.TimeoutExpired:
        helper["process"].kill()
    subprocess.run(["docker", "rm", "-f", helper["name"]], capture_output=True)
    os.environ.pop("SKYSEED_HELPER_SOCKET", None)


def precreate_terminals(deployment, manifest, output, run_output):
    """Create every terminal container in parallel before the attach loop."""
    if not ZERO_INJECT:
        return {}
    import uuid
    from concurrent.futures import ThreadPoolExecutor
    from experiment.ut.attachment import ut_container_argv

    containers = {container["Config"]["Labels"].get(SCENE_ID_LABEL): container
                  for container in deployment.containers().values()
                  if container["Config"]["Labels"].get(SCENE_ID_LABEL)}

    def create(ut):
        name = "skyseed-ut-" + uuid.uuid4().hex[:10]
        directory = run_output / ut["ut_id"]
        directory.mkdir(parents=True, exist_ok=True)
        source = output / "agents" / (ut["ut_id"] + ".json")
        if source.is_file():
            shutil.copyfile(source, directory / "agent.json")
        image = UT_IMAGE or containers[ut["anchor_gs"]]["Config"]["Image"]
        argv = ut_container_argv(name, ut["ut_id"], image, str(directory), ut["echo_address"])
        result = subprocess.run(argv, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError("docker run {}: {}".format(name, result.stderr.strip()))
        pid = int(subprocess.run(["docker", "inspect", "-f", "{{.State.Pid}}", name],
                                 check=True, capture_output=True, text=True).stdout.strip())
        return ut["ut_id"], (name, pid)

    results = {}
    with ThreadPoolExecutor(max_workers=16) as pool:
        for ut_id, value in pool.map(create, manifest["uts"]):
            results[ut_id] = value
    return results




def start_echo_servers(deployment, build, project, manifest, log_root=None):
    containers = {container["Config"]["Labels"].get(SCENE_ID_LABEL): container
                  for container in deployment.containers().values()
                  if container["Config"]["Labels"].get(SCENE_ID_LABEL)}
    servers = {}
    by_network = {}
    for ut in manifest["uts"]:
        network = "{}_net_150_access{}".format(project, ut["access_index"])
        if network in by_network:
            servers[ut["ut_id"]] = by_network[network]
            print("Echo server {} reuses {} on {}".format(ut["ut_id"],
                  by_network[network]["name"], network), flush=True)
            continue
        anchor = containers[ut["anchor_gs"]]
        image = os.environ.get("SKYSEED_ECHO_IMAGE") or anchor["Config"]["Image"]
        name = "{}-echo-{}".format(project, ut["ut_id"])
        _docker("rm", "-f", name, check=False)
        if ZERO_INJECT:
            directory = Path(log_root or ".").resolve()
            directory.mkdir(parents=True, exist_ok=True)
            _docker("run", "-d", "--name", name, "--network", network,
                    "--ip", ut["echo_address"],
                    "--mount", "type=bind,source={},target=/run/echo".format(directory),
                    "--entrypoint", "python3", image, "/opt/echo_server.py", "9000",
                    "/run/echo/echo-server.log")
        else:
            _docker("run", "-d", "--name", name, "--network", network,
                    "--ip", ut["echo_address"], "--entrypoint", "sleep", image, "infinity")
            _docker("cp", str(SCRIPTS / "echo_server.py"), f"{name}:/tmp/echo_server.py")
            _docker("exec", "-d", name, "python3", "/tmp/echo_server.py", "9000",
                    "/var/log/echo-server.log")
        servers[ut["ut_id"]] = {"name": name, "address": ut["echo_address"]}
        by_network[network] = servers[ut["ut_id"]]
        print("Echo server {} {} on {}".format(ut["ut_id"], ut["echo_address"], network),
              flush=True)
    return servers


def mesh_address(counter, host):
    """Keep /30 mesh addresses valid past the 8-bit third octet."""
    if counter < 256:
        return "10.98.{}.{}".format(counter, host)
    index = counter - 256
    subnet = index
    third = 200 + subnet // 63
    fourth = 1 + (subnet % 63) * 4 + (host - 1)
    return "10.98.{}.{}".format(third, fourth)


def setup_control_links(deployment, manifest):
    containers = {container["Config"]["Labels"].get(SCENE_ID_LABEL): container
                  for container in deployment.containers().values()
                  if container["Config"]["Labels"].get(SCENE_ID_LABEL)}
    for index, ut in enumerate(manifest["uts"]):
        satellite = containers[ut["satellite"]]
        ground = containers[ut["anchor_gs"]]
        image = ground["Config"]["Image"]
        sat_pid, ground_pid = str(satellite["State"]["Pid"]), str(ground["State"]["Pid"])
        helper = ["run", "--rm", "--privileged", "--pid", "host", "--network", "host",
                  "--entrypoint", "nsenter", image]
        sat_iface = "ssctl{}0".format(index + 1)
        ground_iface = "ssctl{}1".format(index + 1)
        _docker(*helper, "-t", sat_pid, "-n", "ip", "link", "add", sat_iface,
                "type", "veth", "peer", "name", ground_iface, "netns", ground_pid,
                check=False)
        for pid, address, device in (
                (sat_pid, "10.99.{}.1/30".format(index + 1), sat_iface),
                (ground_pid, "10.99.{}.2/30".format(index + 1), ground_iface)):
            _docker(*helper, "-t", pid, "-n", "ip", "addr", "replace", address,
                    "dev", device, check=False)
            _docker(*helper, "-t", pid, "-n", "ip", "link", "set", device, "up", check=False)
        print("Control link {} {} <-> {}".format(ut["ut_id"], sat_iface, ground_iface), flush=True)


def setup_data_mesh(deployment, output, manifest):
    containers = {container["Config"]["Labels"].get(SCENE_ID_LABEL): container
                  for container in deployment.containers().values()
                  if container["Config"]["Labels"].get(SCENE_ID_LABEL)}
    links = []
    counter = 0
    for ut_index, ut in enumerate(manifest["uts"]):
        anchor = containers[ut["anchor_gs"]]
        for scene_id in ut["satellites"]:
            satellite = containers.get(scene_id)
            if satellite is None:
                continue
            links.append({
                "ut": ut["ut_id"],
                "pool": ut["pool"],
                "scene_id": scene_id,
                "sat_pid": satellite["State"]["Pid"],
                "anchor_pid": anchor["State"]["Pid"],
                "sat_iface": "ssd{}".format(ut_index + 1),
                "anchor_iface": "ssd{}".format(counter),
                "sat_address": mesh_address(counter, 2),
                "anchor_address": mesh_address(counter, 1),
                "routes": ["10.150.{}.0/24".format(ut["access_index"])],
            })
            counter += 1
    configuration = {"links": links}
    path = Path(output) / "agents/mesh.json"
    path.write_text(json.dumps(configuration, indent=2) + "\n")
    image = containers[manifest["uts"][0]["anchor_gs"]]["Config"]["Image"]
    result = _docker("run", "--rm", "--privileged", "--pid", "host", "--network", "host",
                     "-v", f"{SCRIPTS}:/scripts:ro",
                     "-v", f"{Path(output) / 'agents'}:/out",
                     "--entrypoint", "python3", image, "/scripts/setup_data_mesh.py",
                     "/out/mesh.json", check=False)
    print("Data mesh: {} (rc={})".format(result.stdout.strip(), result.returncode), flush=True)
    if result.returncode:
        print(result.stderr[-2000:], flush=True)


def follow_attachment(anchor, state, mapping, pool):
    current = None
    while True:
        try:
            node = json.loads(Path(state).read_text()).get("node")
        except (OSError, ValueError):
            node = None
        info = mapping.get(node) if node else None
        if node != current and info is not None:
            _docker("exec", anchor, "ip", "route", "replace", pool,
                    "via", info["gateway"], "dev", info["iface"], check=False)
            current = node
        time.sleep(0.05)


def start_echo_client(container, address, duration=3600, output=None):
    if ZERO_INJECT and output is not None:
        # Control channel: the image-baked supervisor starts the probe when this
        # file appears, so no docker cp / docker exec is involved.
        Path(output, "start-echo").write_text("")
        return
    _docker("cp", str(SCRIPTS / "echo_client.py"), f"{container}:/tmp/echo_client.py")
    command = ("python3 /tmp/echo_client.py {} 9000 {} /var/log/tcp-echo.log 0.1"
               ).format(address, duration)
    _docker("exec", "-d", container, "sh", "-c", command + " > /var/log/tcp-echo.out 2>&1")


def _summary(log):
    records = []
    for line in log.splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            pass
    echoes = [item for item in records if item.get("kind") == "echo"]
    consecutive = maximum = timeouts = 0
    for item in sorted(records, key=lambda value: value.get("monotonic", 0)):
        if item.get("kind") == "echo":
            consecutive = 0
        elif item.get("kind") == "timeout":
            timeouts += 1
            consecutive += 1
            maximum = max(maximum, consecutive)
    return {
        "echoes": len(echoes),
        "timeouts": timeouts,
        "max_consecutive_timeouts": maximum,
        "last_sequence": max((item.get("sequence", 0) for item in records), default=0),
        "reconnects": max(0, sum(1 for item in records if item.get("kind") == "connected") - 1),
    }


def collect_metrics(attachments, servers, run_output, output, build, manifest):
    from run import _read_log
    per_ut = {}
    for ut, attachment in attachments:
        ut_id = ut["ut_id"]
        if ZERO_INJECT:
            # Everything the terminal writes lives in its mounted directory, so
            # collection reads the host side instead of exec'ing into the container.
            directory = Path(run_output) / ut_id
            ut_log = (directory / "ut-agent.log").read_text(errors="replace") \
                if (directory / "ut-agent.log").is_file() else ""
            client_log = (directory / "tcp-echo.log").read_text(errors="replace") \
                if (directory / "tcp-echo.log").is_file() else ""
            server_path = Path(run_output) / "echo" / "echo-server.log"
            server_log = server_path.read_text(errors="replace") if server_path.is_file() else ""
        else:
            ut_log = _read_log(attachment.container, "ut-agent.log")
            client_log = _docker("exec", attachment.container, "cat", "/var/log/tcp-echo.log",
                                 check=False).stdout
            server_log = _docker("exec", servers[ut_id]["name"], "cat",
                                 "/var/log/echo-server.log", check=False).stdout
        peers = sorted({json.loads(line)["peer"] for line in server_log.splitlines()
                        if '"accepted"' in line})
        assigned = [line.split("IP assigned by GS:", 1)[1].strip()
                    for line in ut_log.splitlines() if "IP assigned by GS:" in line]
        if not ZERO_INJECT:
            # In zero-injection mode both files are already in the terminal's
            # mounted directory (written inside the container, root-owned), so
            # rewriting them from the host would fail with EACCES.
            (Path(run_output) / ut_id / "tcp-echo.jsonl").write_text(client_log)
            (Path(run_output) / ut_id / "ut-agent.log").write_text(ut_log)
        events = []
        path = Path(run_output) / ut_id / "attachment.jsonl"
        if path.is_file():
            for line in path.read_text().splitlines():
                event = json.loads(line)
                if event.get("kind") == "attachment" and event.get("node") \
                        and event.get("previous") != event.get("node"):
                    events.append(event)
        per_ut[ut_id] = {
            "address": assigned[-1] if assigned else None,
            "attached": " - attached " in ut_log,
            "server_peers": peers,
            "server_sees_terminal_pool": any(peer.startswith("192.0.") for peer in peers),
            "tcp_echo": _summary(client_log),
            "attachments": len(events),
            "attached_nodes": sorted({event["node"] for event in events}),
        }
    metrics = {
        "uts": per_ut,
        "all_registered": all(item["address"] for item in per_ut.values()),
        "all_attached": all(item["attached"] for item in per_ut.values()),
        "no_terminal_pool_on_server": not any(
            item["server_sees_terminal_pool"] for item in per_ut.values()),
        "max_consecutive_timeouts": max(
            (item["tcp_echo"]["max_consecutive_timeouts"] for item in per_ut.values()),
            default=0),
        "total_echoes": sum(item["tcp_echo"]["echoes"] for item in per_ut.values()),
        "total_attachments": sum(item["attachments"] for item in per_ut.values()),
        "scheduled_handovers": {
            ut_id: len(build.get("handover_schedules", {}).get(ut_id, ()))
            for ut_id in per_ut
        },
    }
    metrics_dir = Path(run_output) / "observations"
    metrics_dir.mkdir(parents=True, exist_ok=True)
    (metrics_dir / "metrics-multi.json").write_text(
        json.dumps(metrics, indent=2) + "\n")
    print("Multi-UT metrics: " + json.dumps(metrics, indent=2), flush=True)
    return metrics


if __name__ == "__main__":
    output = Path(os.environ.get("SKYSEED_OUTPUT", Path(__file__).parent / "output"))
    scene = Scene.load(output / "scene/scene.scene")
    build = json.loads((output / "build.json").read_text())
    manifest = json.loads((output / "agents/manifest.json").read_text())
    only = os.environ.get("SKYSEED_ONLY_UT")
    if only:
        manifest["uts"] = [ut for ut in manifest["uts"] if ut["ut_id"] == only]
        if not manifest["uts"]:
            raise SystemExit("unknown SKYSEED_ONLY_UT: " + only)
    plans = output / "plans/physical/bpf.plan"
    run_output = output / "runs" / datetime.now().strftime("run-%Y%m%d-%H%M%S")
    project = os.environ.get("SKYSEED_PROJECT", "skyseed-s4")
    deployment = Deployment(output / "seed/deployment", project=project,
                            compose_file="docker-compose.runtime.yml")
    console = RunConsole(output, run_output, build)
    bundle = runtime_bundle(output)
    servers = {}
    helper = None
    precreated = {}
    try:
        console.phase("Deploying {} satellites, {} GS, {} UTs".format(
            build["satellites"], build["ground_stations"], len(manifest["uts"])))
        with deployment:
            console.phase("Containers ready; starting echo endpoints and access links")
            servers = start_echo_servers(deployment, build, project, manifest,
                                         log_root=run_output / "echo")
            setup_control_links(deployment, manifest)
            setup_data_mesh(deployment, output, manifest)
            if os.environ.get("SKYSEED_AGENTS", "1") == "1":
                start_node_agents(deployment, output)
            helper = start_persistent_helper(run_output)
            precreated = precreate_terminals(deployment, manifest, output, run_output)
            for ut in manifest["uts"]:
                _docker("exec", ut["anchor_gs"], "sysctl", "-w",
                        "net.netfilter.nf_conntrack_tcp_timeout_established=86400",
                        check=False)
            container_map = {container["Config"]["Labels"].get(SCENE_ID_LABEL): container
                             for container in deployment.containers().values()
                             if container["Config"]["Labels"].get(SCENE_ID_LABEL)}
            with Runner(load_plans(plans), deployment, output=run_output) as runner:
                console.phase("Runner ready; preparing {} UT attachments".format(
                    len(manifest["uts"])))
                mesh = json.loads((output / "agents/mesh-map.json").read_text())
                attachments = []
                with ExitStack() as stack:
                    containers = {container["Config"]["Labels"].get(SCENE_ID_LABEL):
                                  container["Name"].lstrip("/")
                                  for container in deployment.containers().values()
                                  if container["Config"]["Labels"].get(SCENE_ID_LABEL)}
                    replay_mode = os.environ.get("SKYSEED_ZONE_SCHEDULE_REPLAY") == "1"
                    schedule_origin_file = (run_output / "schedule-origin.json"
                                             if replay_mode else None)
                    for ut_index, ut in enumerate(manifest["uts"]):
                        ut_output = run_output / ut["ut_id"]
                        ut_output.mkdir(parents=True, exist_ok=True)
                        attachment = stack.enter_context(TerminalAttachment(
                            scene, deployment, plans, ut_output,
                            ground_stations=[ut["anchor_gs"]],
                            agent_config=output / "agents" / (ut["ut_id"] + ".json"),
                            initial_node=ut["satellite"],
                            ut_pool_prefix=ut["pool"],
                            extra_ground_ips=(ut["echo_address"],),
                            runtime_bundle=bundle,
                            zone=ut["zone"], ut_id=ut["ut_id"],
                            precreated=precreated.get(ut["ut_id"]),
                            containers=container_map,
                            interface="ssut{}".format(ut_index + 1),
                            access_base="169.254.{}.0/30".format(11 + ut_index),
                            execution_file=run_output / "execution.jsonl",
                            zone_schedule=build.get("zone_handover_schedules", {}).get(ut["zone"]),
                            schedule_origin_file=schedule_origin_file))
                        attachments.append((ut, attachment))
                        start_echo_client(attachment.container, ut["echo_address"],
                                          output=ut_output)
                        threading.Thread(
                            target=follow_attachment,
                            args=(containers[ut["anchor_gs"]],
                                  ut_output / "attachment-state.json",
                                  mesh[ut["ut_id"]]["links"],
                                  ut["service_address"] + "/32" if SLASH32 else ut["pool"]),
                            daemon=True).start()
                    # Downlink from the anchoring GS must enter the label table:
                    # replies arrive forwarded on the GS access interface, which
                    # the locally-generated (iif lo) injection rules never match.
                    if SLASH32:
                        downlink_pools = {os.environ.get("SKYSEED_ADDRESS_POOL", "198.19.0.0/16")}
                    else:
                        downlink_pools = {ut["pool"] for ut in manifest["uts"]}
                    for anchor_gs in sorted({ut["anchor_gs"] for ut in manifest["uts"]}):
                        access_index = next(ut["access_index"] for ut in manifest["uts"]
                                            if ut["anchor_gs"] == anchor_gs)
                        for pool in sorted(downlink_pools):
                            _docker("exec", containers[anchor_gs], "ip", "rule", "add",
                                    "from", "all", "to", pool,
                                    "iif", "access{}".format(access_index),
                                    "lookup", "21331", "pref", "1", check=False)
                    if schedule_origin_file is not None:
                        schedule_origin_file.write_text(
                            json.dumps({"origin": time.monotonic()}) + "\n")
                    console.watch(runner)
                    runner.run()
                    console.finish()
                    collect_metrics(attachments, servers, run_output, output, build, manifest)
                    console.phase("Releasing runtime resources")
    finally:
        stop_persistent_helper(helper)
        for server in servers.values():
            _docker("rm", "-f", server["name"], check=False)
        console.close()
    print("Runtime records: {}".format(run_output))
