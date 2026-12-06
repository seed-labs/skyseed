"""Run saved S4 plans repeatedly; Ctrl+C stops and releases owned resources."""
from contextlib import nullcontext
from datetime import datetime
from functools import partial
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import threading
import time

import skyseed.ut
from skyseed import Scene, Deployment, Runner, load_plans
from experiment.console import RunConsole
from experiment.repetition import RepeatedPlans
from experiment.ut import TerminalAttachment
from tools.internet_map import InternetMap, ensure_image
from experiment.map_store import map_store
from experiment.ut.map import display_terminal

SCENE_ID_LABEL = "org.seedsecuritylabs.seedemu.meta.skyseed.scene_id"
SCRIPTS = Path(__file__).resolve().parent / "experiment/ut"
ECHO_ADDRESS = os.environ.get("SKYSEED_ECHO_ADDRESS", "10.150.13.10")
ECHO_PORT = int(os.environ.get("SKYSEED_ECHO_PORT", "9000"))
RUNTIME_FILES = (
    "protocol.py", "transport.py", "signing.py", "logfmt.py",
    "assignment.py", "geometry.py",
    "agents/ut_client.py", "agents/gs_service.py", "agents/sat_agent.py",
)


def runtime_bundle(output):
    """One tarball of the M1 runtime, synced into nodes before agents start.

    The image already contains this tree; re-syncing keeps a running experiment
    aligned with the checkout without paying a full image rebuild per edit.
    """
    bundle = Path(output) / "agents/runtime.tgz"
    bundle.parent.mkdir(parents=True, exist_ok=True)
    source = Path(skyseed.ut.__file__).resolve().parent
    with tarfile.open(bundle, "w:gz") as archive:
        for relative in RUNTIME_FILES:
            archive.add(source / relative, arcname=relative)
    return bundle


def sync_runtime(container, bundle):
    _docker("exec", container, "mkdir", "-p", "/opt/skyseed-ut/agents")
    _docker("cp", str(bundle), f"{container}:/tmp/skyseed-ut.tgz")
    _docker("exec", container, "tar", "-xzf", "/tmp/skyseed-ut.tgz", "-C", "/opt/skyseed-ut")


def start_echo_server(deployment, build, project):
    """Ground-side echo endpoint behind the anchor's NAT egress.

    It sits on the anchor's access network, not on the GS itself, so the
    masquerade rule is actually traversed and the peer address it records is
    evidence about what the ground side can see.
    """
    containers = deployment.containers()
    anchor = build["experiment"]["anchor_gs"]
    anchor_container = next(
        container for container in containers.values()
        if container["Config"]["Labels"].get(SCENE_ID_LABEL) == anchor)
    image = anchor_container["Config"]["Image"]
    name = project + "-echo"
    network = os.environ.get("SKYSEED_ECHO_NETWORK", project + "_net_150_access13")
    _docker("rm", "-f", name, check=False)
    _docker("run", "-d", "--name", name, "--network", network, "--ip", ECHO_ADDRESS,
            "--entrypoint", "sleep", image, "infinity")
    _docker("cp", str(SCRIPTS / "echo_server.py"), f"{name}:/tmp/echo_server.py")
    _docker("exec", "-d", name, "python3", "/tmp/echo_server.py",
            str(ECHO_PORT), "/var/log/echo-server.log")
    print(f"Echo server {ECHO_ADDRESS}:{ECHO_PORT} on {network}", flush=True)
    return name


def wait_ut_lease(container, timeout=150.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = _docker("exec", container, "ip", "-4", "-o", "addr", "show", "svc", check=False)
        if "192.0.2." in result.stdout:
            return True
        time.sleep(0.5)
    return False


def start_echo_client(container, duration=620):
    _docker("cp", str(SCRIPTS / "echo_client.py"), f"{container}:/tmp/echo_client.py")
    command = ("python3 /tmp/echo_client.py {} {} {} /var/log/tcp-echo.log 0.1"
               ).format(ECHO_ADDRESS, ECHO_PORT, duration)
    _docker("exec", "-d", container, "sh", "-c", command + " > /var/log/tcp-echo.out 2>&1")
    print(f"TCP echo probe -> {ECHO_ADDRESS}:{ECHO_PORT}", flush=True)


def collect_metrics(ut, echo_container, run_output, output, build):
    ut_log = _read_log(ut, "ut-agent.log")
    client_log = _docker("exec", ut, "cat", "/var/log/tcp-echo.log", check=False).stdout
    server_log = _docker("exec", echo_container, "cat", "/var/log/echo-server.log",
                         check=False).stdout
    assigned = [line.split("IP assigned by GS:", 1)[1].strip()
                for line in ut_log.splitlines() if "IP assigned by GS:" in line]
    peers = sorted({json.loads(line)["peer"] for line in server_log.splitlines()
                    if '"accepted"' in line})
    summaries = [json.loads(line) for line in client_log.splitlines()
                 if line.startswith('{"') and '"summary"' in line]
    if summaries:
        summary = summaries[-1]
    else:
        records = [json.loads(line) for line in client_log.splitlines() if line.startswith("{")]
        consecutive = maximum = timeouts = echoes = 0
        for item in records:
            if item.get("kind") == "echo":
                echoes += 1
                consecutive = 0
            elif item.get("kind") == "timeout":
                timeouts += 1
                consecutive += 1
                maximum = max(maximum, consecutive)
        summary = {"sequence": max((item.get("sequence", 0) for item in records), default=0),
                   "accepted": echoes, "timeouts": timeouts,
                   "max_consecutive_timeouts": maximum,
                   "reconnects": sum(1 for item in records if item.get("kind") == "connected")}
    attachments = []
    attachment_file = run_output / "attachment.jsonl"
    if attachment_file.is_file():
        for line in attachment_file.read_text().splitlines():
            event = json.loads(line)
            if event["kind"] == "attachment" and event.get("node") and event.get("previous") != event.get("node"):
                attachments.append(event)
    metrics = {
        "ut_log_ip": assigned[-1] if assigned else None,
        "ut_attached": any(" - attached " in line for line in ut_log.splitlines()),
        "server_peers": peers,
        "server_sees_terminal_pool": any(peer.startswith("192.0.2.") for peer in peers),
        "tcp_echo": summary,
        "attachments": len(attachments),
        "attached_nodes": sorted({event["node"] for event in attachments}),
        "scheduled_handovers": len(build.get("handover_schedule", ())),
    }
    (output / "observations/metrics-b.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print("Metrics: " + json.dumps(metrics, indent=2), flush=True)
    return metrics


def _docker(*arguments, check=True):
    return subprocess.run(["docker", *arguments], check=check, capture_output=True, text=True)


def _container_names(project):
    result = _docker("ps", "-a", "--filter", f"label=com.docker.compose.project={project}",
                     "--format", "{{.Names}}")
    return [line for line in result.stdout.splitlines() if line]


def _containers(project):
    names = _container_names(project)
    if not names:
        return {}
    result = _docker("inspect", *names)
    return {item["Name"].lstrip("/"): item for item in json.loads(result.stdout)}


def _put_config(container, source):
    _docker("exec", container, "mkdir", "-p", "/etc/ut")
    _docker("cp", str(source), f"{container}:/etc/ut/agent.json")


def _start_agent(container, script, log):
    command = ("PYTHONPATH=/opt/skyseed-ut python3 /opt/skyseed-ut/agents/{} "
               "--config /etc/ut/agent.json > /var/log/{} 2>&1").format(script, log)
    _docker("exec", "-d", container, "sh", "-c", command)


def _read_log(container, name):
    result = _docker("exec", container, "cat", "/var/log/" + name, check=False)
    return result.stdout if result.returncode == 0 else ""


def run_minimal(output):
    """Milestone A: start three containers, inject configs, verify registration."""
    output = Path(output)
    manifest = json.loads((output / "agents/manifest.json").read_text())
    project = os.environ.get("SKYSEED_PROJECT", "skyseed-min")
    compose = output / "seed/deployment/docker-compose.runtime.yml"
    print(f"[1/4] Starting three-node deployment ({project})", flush=True)
    subprocess.run(["docker", "compose", "-f", str(compose), "-p", project, "up", "-d"], check=True)
    try:
        containers = _containers(project)
        by_scene = {item["Config"]["Labels"].get(SCENE_ID_LABEL): name
                    for name, item in containers.items()
                    if item["Config"]["Labels"].get(SCENE_ID_LABEL)}
        ut = next((name for name, item in containers.items()
                   if item["Config"]["Labels"].get(
                       "org.seedsecuritylabs.seedemu.meta.nodename") == "ut"), None)
        if ut is None:
            raise RuntimeError(f"UT container not found in {sorted(containers)}")
        roles = {manifest["satellite"]: (by_scene[manifest["satellite"]], "sat_agent.py", "sat-agent.log"),
                 manifest["anchor_gs"]: (by_scene[manifest["anchor_gs"]], "gs_service.py", "gs-agent.log")}
        print(f"[2/4] Injecting configs: UT={ut}, satellite={roles[manifest['satellite']][0]}, "
              f"GS={roles[manifest['anchor_gs']][0]}", flush=True)
        for node_id, (container, _script, _log) in roles.items():
            _put_config(container, output / "agents" / f"{node_id}.json")
        _put_config(ut, output / "agents/ut.json")

        print("[3/4] Starting agents (GS -> satellite -> UT)", flush=True)
        for node_id in (manifest["anchor_gs"], manifest["satellite"]):
            container, script, log = roles[node_id]
            _start_agent(container, script, log)
        time.sleep(1.0)
        _start_agent(ut, "ut_client.py", "ut-agent.log")

        print("[4/4] Waiting for REGISTER -> OFFER", flush=True)
        deadline = time.time() + float(os.environ.get("SKYSEED_MINIMAL_TIMEOUT", "60"))
        ut_log = gs_log = sat_log = ""
        while time.time() < deadline:
            ut_log = _read_log(ut, "ut-agent.log")
            gs_log = _read_log(roles[manifest["anchor_gs"]][0], "gs-agent.log")
            sat_log = _read_log(roles[manifest["satellite"]][0], "sat-agent.log")
            if "IP assigned by GS:" in ut_log:
                break
            time.sleep(1.0)

        assigned = [line for line in ut_log.splitlines() if "IP assigned by GS:" in line]
        if not assigned:
            print("FAILED: UT did not receive an OFFER", flush=True)
            print("---- ut-agent.log ----\n" + ut_log[-4000:], flush=True)
            print("---- sat-agent.log ----\n" + sat_log[-4000:], flush=True)
            print("---- gs-agent.log ----\n" + gs_log[-4000:], flush=True)
            return 1
        print("SUCCESS:", assigned[-1], flush=True)
        print("  UT   attached: {}".format(any(" - attached " in line for line in ut_log.splitlines())), flush=True)
        print("  GS   registered: {}".format(any(" - registered " in line for line in gs_log.splitlines())), flush=True)
        print("  SAT  relay_uplink: {}".format(any(" - relay_uplink " in line for line in sat_log.splitlines())), flush=True)
        address = assigned[-1].split("IP assigned by GS:", 1)[1].strip()
        check = _docker("exec", ut, "ip", "-4", "-o", "addr", "show", "svc", check=False)
        print("  UT   svc address: {}".format(check.stdout.strip() or "missing"), flush=True)
        if address not in check.stdout:
            print("FAILED: leased address is not configured on svc", flush=True)
            return 1
        print("  logs: docker exec {} cat /var/log/ut-agent.log".format(ut), flush=True)
        return 0
    finally:
        if os.environ.get("SKYSEED_KEEP") == "1":
            print("Keeping containers (SKYSEED_KEEP=1)", flush=True)
        else:
            subprocess.run(["docker", "compose", "-f", str(compose), "-p", project, "down",
                            "--remove-orphans"], check=False)


# Manual testing keeps nodes and application sockets alive across 600 s cycles.
SHOW_MAP = os.environ.get("SKYSEED_MAP", "1") == "1"
REPEAT = os.environ.get("SKYSEED_REPEAT", "1") == "1"  # False: execute the saved interval once.


def start_node_agents(deployment, output):
    """Inject 205 configs and start the 204 node agents before Runner.

    The GS and satellite agents only listen: their data-plane work is the
    compiled plan, so starting them early lets registration overlap Runner
    preparation instead of serialising after it.
    """
    manifest_path = Path(output) / "agents/manifest.json"
    if not manifest_path.is_file():
        print("No agent manifest; skipping node agent startup", flush=True)
        return
    manifest = json.loads(manifest_path.read_text())
    by_scene = {}
    for container in deployment.containers().values():
        identity = container["Config"]["Labels"].get(SCENE_ID_LABEL)
        if identity is not None:
            by_scene[identity] = container["Name"].lstrip("/")
    started = []
    bundle = runtime_bundle(output)
    order = list(dict.fromkeys(
        [manifest["anchor_gs"], manifest["satellite"], *manifest["nodes"]]))
    for index, node_id in enumerate(order, start=1):
        meta = manifest["nodes"].get(node_id)
        if meta is None:
            continue
        container = by_scene.get(node_id)
        if container is None:
            print(f"  missing container for {node_id}", flush=True)
            continue
        sync_runtime(container, bundle)
        script = "gs_service.py" if meta["role"] == "gs" else "sat_agent.py"
        source = Path(output) / "agents" / f"{node_id}.json"
        _docker("exec", container, "mkdir", "-p", "/etc/ut")
        _docker("cp", str(source), f"{container}:/etc/ut/agent.json")
        command = ("PYTHONPATH=/opt/skyseed-ut python3 /opt/skyseed-ut/agents/{} "
                   "--config /etc/ut/agent.json > /var/log/{}.log 2>&1").format(script, meta["role"])
        _docker("exec", "-d", container, "sh", "-c", command)
        started.append(container)
        if index % 25 == 0:
            print(f"  agents started: {index}/{len(order)}", flush=True)
    print(f"Started {len(started)} node agents", flush=True)


def setup_data_path(deployment, manifest, timeout=120.0):
    """Teach the anchor's kernel how to send terminal replies into the labels.

    The mesh script gives every satellite a static uplink; the return direction
    is the compiled label path, entered through the Runner's local-injection
    veth.  A forwarded NAT reply is not locally originated, so it needs this
    ordinary route instead of the Runner's ``iif lo`` policy rule.
    """
    by_scene = {}
    for container in deployment.containers().values():
        identity = container["Config"]["Labels"].get(SCENE_ID_LABEL)
        if identity is not None:
            by_scene[identity] = container["Name"].lstrip("/")
    ground = by_scene.get(manifest.get("anchor_gs"))
    pool = manifest.get("ut_pool")
    if not ground or not pool:
        print("Data path: missing anchor facts; skipping", flush=True)
        return
    for _ in range(int(timeout / 0.5)):
        if _docker("exec", ground, "ip", "link", "show", "sslocalout", check=False).returncode == 0:
            break
        time.sleep(0.5)
    result = _docker("exec", ground, "ip", "route", "replace", pool,
                     "via", "169.254.0.1", "dev", "sslocalout", "onlink", check=False)
    print("Data path anchor {} via sslocalout: {} {}".format(
        pool, result.returncode, result.stderr.strip()), flush=True)


def setup_control_link(deployment, manifest):
    """A control-only veth between the bootstrap satellite and its anchor.

    The data-plane veths carry the BPF classifier; a UDP control packet to the
    GS's local address is not in that table and is dropped.  Like the gNB's
    control bearer, registration needs its own link that the forwarding plan
    never touches.
    """
    by_scene = {}
    for container in deployment.containers().values():
        identity = container["Config"]["Labels"].get(SCENE_ID_LABEL)
        if identity is not None:
            by_scene[identity] = container
    satellite = by_scene.get(manifest.get("satellite"))
    ground = by_scene.get(manifest.get("anchor_gs"))
    if satellite is None or ground is None:
        print("Control link: bootstrap nodes not found", flush=True)
        return
    image = ground["Config"]["Image"]
    sat_pid, ground_pid = str(satellite["State"]["Pid"]), str(ground["State"]["Pid"])
    helper = ["run", "--rm", "--privileged", "--pid", "host", "--network", "host",
              "--entrypoint", "nsenter", image]
    _docker(*helper, "-t", sat_pid, "-n", "ip", "link", "add", "ssctl0", "type", "veth",
            "peer", "name", "ssctl1", "netns", ground_pid, check=False)
    for pid, address, device in ((sat_pid, "10.99.0.1/30", "ssctl0"),
                                 (ground_pid, "10.99.0.2/30", "ssctl1")):
        _docker(*helper, "-t", pid, "-n", "ip", "addr", "replace", address, "dev", device,
                check=False)
        _docker(*helper, "-t", pid, "-n", "ip", "link", "set", device, "up", check=False)
    print("Control link ssctl0 10.99.0.1 <-> ssctl1 10.99.0.2", flush=True)


def setup_data_mesh(deployment, output):
    """One static uplink veth per satellite to the anchor (see the script)."""
    by_scene = {}
    for container in deployment.containers().values():
        identity = container["Config"]["Labels"].get(SCENE_ID_LABEL)
        if identity is not None:
            by_scene[identity] = container
    manifest = json.loads((Path(output) / "agents/manifest.json").read_text())
    anchor = by_scene.get(manifest["anchor_gs"])
    if anchor is None:
        print("Data mesh: anchor not found", flush=True)
        return
    satellites = [[node, by_scene[node]["State"]["Pid"]]
                  for node in manifest["nodes"] if node in by_scene
                  and manifest["nodes"][node]["role"] == "satellite"]
    configuration = {"anchor_pid": anchor["State"]["Pid"], "satellites": satellites}
    path = Path(output) / "agents/mesh.json"
    path.write_text(json.dumps(configuration, indent=2) + "\n")
    image = anchor["Config"]["Image"]
    result = _docker("run", "--rm", "--privileged", "--pid", "host", "--network", "host",
                     "-v", f"{SCRIPTS}:/scripts:ro", "-v", f"{Path(output) / 'agents'}:/out",
                     "--entrypoint", "python3", image, "/scripts/setup_data_mesh.py",
                     "/out/mesh.json", check=False)
    print("Data mesh: {} (rc={})".format(result.stdout.strip(), result.returncode), flush=True)
    if result.returncode:
        print(result.stderr[-2000:], flush=True)


def follow_attachment(deployment, output, run_output):
    """Point the anchor's return route at the satellite the UT is attached to.

    The static mesh provides one veth per satellite; the attachment state file
    is the authority on which of them currently reaches the terminal.  Polling
    it keeps the ground-to-terminal direction aligned with the same handover
    that moved the access veth.
    """
    mapping_path = Path(output) / "agents/mesh-map.json"
    if not mapping_path.is_file():
        return
    mapping = json.loads(mapping_path.read_text())
    by_scene = {}
    for container in deployment.containers().values():
        identity = container["Config"]["Labels"].get(SCENE_ID_LABEL)
        if identity is not None:
            by_scene[identity] = container["Name"].lstrip("/")
    manifest = json.loads((Path(output) / "agents/manifest.json").read_text())
    anchor = by_scene.get(manifest["anchor_gs"])
    if anchor is None:
        return
    state = Path(run_output) / "attachment-state.json"
    current = None
    while True:
        try:
            node = json.loads(state.read_text()).get("node")
        except (OSError, ValueError):
            node = None
        if node and node != current and node in mapping:
            index = mapping[node]
            _docker("exec", anchor, "ip", "route", "replace", "192.0.2.0/24",
                    "via", "10.98.{}.2".format(index), "dev", "ssd{}".format(index),
                    check=False)
            current = node
        time.sleep(0.05)


def live_map(scene, deployment, repetition, run_output, store, build):
    if not SHOW_MAP or repetition is None:
        return nullcontext()
    positions = run_output.parents[1] / "observations/map-positions.json"
    return InternetMap(
        scene, deployment, repetition.iterate(cycles=2) if REPEAT else repetition.plans, run_output,
        store=store, period=repetition.seconds if REPEAT else None, zones=build["routing"].get("associations"),
        extra=partial(display_terminal, scene, run_output), positions=positions if positions.is_file() else None,
    )


if __name__ == "__main__":
    output = Path(os.environ.get("SKYSEED_OUTPUT", Path(__file__).parent / "output"))
    if os.environ.get("SKYSEED_MINIMAL") == "1":
        raise SystemExit(run_minimal(output))
    if SHOW_MAP:
        ensure_image()
    scene = Scene.load(output / "scene/scene.scene")
    plans = output / "plans/physical/bpf.plan"
    run_output = output / "runs" / datetime.now().strftime("run-%Y%m%d-%H%M%S")
    build = json.loads((output / "build.json").read_text())
    project = os.environ.get("SKYSEED_PROJECT", "skyseed-s4")
    deployment = Deployment(output / "seed/deployment", project=project,
                            compose_file="docker-compose.runtime.yml")
    console = RunConsole(output, run_output, build)
    agents = output / "agents"
    manifest_path = agents / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}

    try:
        if REPEAT:
            repetition = RepeatedPlans(load_plans(plans))
            stream = repetition.iterate()
        else:
            # One pass does not need the cycle-boundary reconstruction, and the
            # saved plan may contain a link update whose establish is in the
            # same batch.
            repetition = None
            stream = load_plans(plans)
        console.phase(f"Deploying {build['satellites']} satellites and {build['ground_stations']} GS")
        with (map_store(run_output.name) if SHOW_MAP else nullcontext()) as store, deployment:
            console.phase("Containers ready; preparing Runner and BPF tables")
            echo_container = start_echo_server(deployment, build, project)
            if manifest:
                setup_control_link(deployment, manifest)
                setup_data_mesh(deployment, output)
            if os.environ.get("SKYSEED_AGENTS", "1") == "1":
                start_node_agents(deployment, output)
            with Runner(stream, deployment, output=run_output, store=store) as runner:
                console.phase("Runner ready; preparing UT attachment")
                with TerminalAttachment(
                        scene, deployment, plans, run_output,
                        ground_stations=build["experiment"]["ground_stations"],
                        repetition=repetition if REPEAT else None,
                        agent_config=(agents / "ut.json") if manifest else None,
                        initial_node=manifest.get("satellite"),
                        ut_pool_prefix=manifest.get("ut_pool"),
                        extra_ground_ips=(ECHO_ADDRESS,),
                        runtime_bundle=runtime_bundle(output) if manifest else None) as attachment:
                    start_echo_client(attachment.container)
                    threading.Thread(target=follow_attachment,
                                     args=(deployment, output, run_output), daemon=True).start()
                    with live_map(scene, deployment, repetition, run_output, store, build):
                        console.watch(runner)
                        runner.run()
                        console.finish()
                        collect_metrics(attachment.container, echo_container, run_output, output, build)
                        console.phase("Releasing runtime resources")
    finally:
        console.close()

    print(f"Runtime records: {run_output}")
