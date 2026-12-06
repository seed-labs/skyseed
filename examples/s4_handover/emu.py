"""Build SEED artifacts and reusable Docker images; do not start containers."""
import os
from pathlib import Path

from seedemu import Docker, Routing
from skyseed import Scene, SkyBase, SkyEmulator
from tools.deployment.build_images import build_images
from experiment.ut.runtime import install as install_agent_runtime

# Milestone A topology addresses.  Kept here because the emulator owns node
# addressing; simu.py and run.py read the same values from the generated
# manifest instead of re-deriving them.
MINIMAL_BACKBONE = "10.150.0.0/24"
MINIMAL_ACCESS = "10.200.0.0/24"
MINIMAL_SATELLITE_BACKBONE = "10.150.0.2"
MINIMAL_GS_BACKBONE = "10.150.0.3"
MINIMAL_SATELLITE_ACCESS = "10.200.0.2"
MINIMAL_UT_ACCESS = "10.200.0.3"


def _forwarding(node) -> None:
    node.appendStartCommand(
        "sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || true; "
        "for _f in /proc/sys/net/ipv4/conf/*/rp_filter; do "
        "echo 0 > \"$_f\" 2>/dev/null || true; done")


def build_minimal(scene, seed: Path) -> None:
    """Three nodes: one UT, one satellite and its anchor GS.

    Static addressing is deliberate: milestone A is about the control protocol,
    not the label path.  The UT's only route is its access link, so REGISTER
    reaches the satellite; the satellite relays it to the GS over the backbone.
    """
    emulator = SkyEmulator()
    base = SkyBase()
    domain = base.createSkyAutonomousSystem(150)
    domain.loadScene(scene)
    domain.createNetwork("backbone", MINIMAL_BACKBONE)
    domain.createNetwork("access", MINIMAL_ACCESS)

    satellites = scene.get_satellites()
    grounds = scene.get_ground_stations()
    if len(satellites) != 1 or len(grounds) != 1:
        raise ValueError("minimal topology expects exactly one satellite and one ground station")
    satellite = domain.getNode(satellites[0].node_id)
    ground = domain.getNode(grounds[0].node_id)
    satellite.joinNetwork("backbone", MINIMAL_SATELLITE_BACKBONE)
    satellite.joinNetwork("access", MINIMAL_SATELLITE_ACCESS)
    ground.joinNetwork("backbone", MINIMAL_GS_BACKBONE)

    ut = domain.createHost("ut")
    ut.joinNetwork("access", MINIMAL_UT_ACCESS)
    for node in (satellite, ground, ut):
        node.setPrivileged(True)
        install_agent_runtime(node)
    _forwarding(satellite)
    _forwarding(ground)
    ut.appendStartCommand(
        "ip route replace default via {} dev access || true".format(MINIMAL_SATELLITE_ACCESS))

    emulator.addLayer(base)
    emulator.dump(str(seed / "emulator.bin"))
    emulator.render()
    emulator.compile(Docker(internetMapEnabled=False), str(seed / "deployment"), override=True)


if __name__ == "__main__":
    output = Path(os.environ.get("SKYSEED_OUTPUT", Path(__file__).parent / "output"))
    scene = Scene.load(output / "scene/scene.scene")
    seed = output / "seed"
    seed.mkdir(parents=True, exist_ok=True)

    if os.environ.get("SKYSEED_MINIMAL") == "1":
        build_minimal(scene, seed)
    else:
        emulator = SkyEmulator()
        base = SkyBase()
        satellite_as = base.createSkyAutonomousSystem(150)
        satellite_as.loadScene(scene)

        # Static GS access interfaces belong to SEED. Dynamic satellite links
        # are created later by Runner from the compiled link plan.
        for index, station in enumerate(scene.get_ground_stations()):
            network = f"access{index}"
            satellite_as.createNetwork(network, f"10.150.{index}.0/24")
            satellite_as.getNode(station.node_id).joinNetwork(network, f"10.150.{index}.254")
        # M1 agents are copied into every node image here; their configuration
        # is generated after planning and injected by run.py.
        for node_id, node in satellite_as.getSceneNodes().items():
            install_agent_runtime(node)
        emulator.addLayer(base)
        emulator.addLayer(Routing())

        emulator.dump(str(seed / "emulator.bin"))
        emulator.render()
        emulator.compile(Docker(internetMapEnabled=False), str(seed / "deployment"), override=True)
    # Repository Tool: build reusable Docker images from SEED output.
    # ``SKYSEED_SKIP_IMAGES=1`` writes the same compose/deployment without
    # building images, which is enough for plan generation or a CI check.
    if os.environ.get("SKYSEED_SKIP_IMAGES") != "1":
        build_images(seed / "deployment")
    print(f"Reusable emulator, Compose and images ready: {seed}")
