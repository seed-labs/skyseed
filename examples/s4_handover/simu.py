"""Precompute the S4 plans and save optional drawing observations."""
import json
import os
from datetime import timedelta
from pathlib import Path
from time import perf_counter

from skyseed import Scene, PlanningControl, PlanCompiler, save_plans
from skyseed.pc.link import PeriodicLinkPlanModel
from tools.observation.plan_views import save_context
from experiment.ut.routing import TerminalRoutingModel
from experiment.ut.bootstrap import bootstrap
from experiment.ut.node_configs import full_configs, minimal_configs, save_configs
from experiment.ut.links import AnchoredLinkSelection
from experiment.perturbation import RegionalGroundOutage
from experiment.configuration import save_configuration


# One anchor per zone is the "fixed GS" mode: the association is chosen once and
# never re-derived, so a handover only ever moves the label it pushes.
ANCHORS_PER_ZONE = int(os.environ.get("SKYSEED_ANCHORS_PER_ZONE", "3"))
# Centralised NAT at the anchor GS: the translated prefix and the egress
# interface are deployment facts, declared here so they can be compiled into the
# plan instead of living in a shell script beside it.
NAT_PREFIX = os.environ.get("SKYSEED_NAT_PREFIX", "")
NAT_EGRESS = os.environ.get("SKYSEED_NAT_EGRESS", "")
NAT_BACKEND = os.environ.get("SKYSEED_NAT_BACKEND", "legacy")


if __name__ == "__main__":
    started = perf_counter()
    output = Path(os.environ.get("SKYSEED_OUTPUT", Path(__file__).parent / "output"))
    if os.environ.get("SKYSEED_MINIMAL") == "1":
        # Milestone A has no label path to plan: the topology is static and all
        # three agents only need their runtime configuration.
        print("[1/2] Loading three-node scene...", flush=True)
        scene = Scene.load(output / "scene/scene.scene")
        generated = minimal_configs(scene)
        manifest = save_configs(output, generated)
        experiment = scene.data["experiment"]
        satellite = generated["manifest"]["satellite"]
        print("      UT -> satellite {} -> anchor GS {}".format(
            satellite, generated["manifest"]["anchor_gs"]), flush=True)
        print("      zone {}; configs: {}".format(experiment["zone"], manifest), flush=True)
        print(f"Finished in {perf_counter() - started:.1f}s.", flush=True)
        raise SystemExit(0)
    print("[1/5] Loading scene and preparing models...", flush=True)
    scene = Scene.load(output / "scene/scene.scene")
    pc = PlanningControl(scene)
    physical = pc.get_layer("physical-layer")
    link = pc.get_layer("link-layer")
    network = pc.get_layer("network-layer")

    # Optional Tool observations: preserve decisions that plans do not contain.
    link_evaluations = []
    route_evaluations = []
    link.set_plan_model(PeriodicLinkPlanModel, model_options={"observer": link_evaluations.append})
    # Example extensions: UT ingress classification and a regional GS outage.
    network.set_routing_hook(TerminalRoutingModel, model_options={
        "ground_stations_per_zone": ANCHORS_PER_ZONE, "observer": route_evaluations.append})
    link.set_perturbation_hook(RegionalGroundOutage)

    duration = int(os.environ.get("SKYSEED_DURATION", "600"))
    start = scene.get_shells()[0].epoch

    # Real attach before any route is planned: the terminal picks its highest
    # satellite, that satellite picks a reachable GS, and the pair is locked for
    # the rest of the run.  Every later consumer reads this one decision.
    print("[2/6] Bootstrapping the anchor (best satellite -> reachable GS)...", flush=True)
    access = bootstrap(scene, physical, start)
    decision = scene.data["experiment"]["bootstrap"]
    print("      satellite {} at {:.1f} deg -> anchor {} at {:.1f} deg ({:.0f} km feeder)".format(
        decision["satellite"], decision["satellite_elevation_deg"], decision["anchor_gs"],
        decision["anchor_elevation_deg"], decision["feeder_distance_m"] / 1000), flush=True)
    print("      visible satellites above the terminal: {}".format(
        decision["visible_satellites"]), flush=True)
    # The reference selection ranks all GS links by elevation and caps each GS
    # at four.  The bootstrap feeder is chosen for the terminal, so it can lose
    # that ranking; force just this pair so registration has a path at t=0.
    link.set_selection_hook(AnchoredLinkSelection, model_options={
        "forced": ((decision["satellite"], decision["anchor_gs"]),)})
    (output / "bootstrap.json").write_text(json.dumps(
        {"ut_access_plan": scene.data["experiment"]["ut_access_plan"],
         "bootstrap": decision}, indent=2) + "\n")

    end = start + timedelta(seconds=duration)
    cursor = start
    print(f"[3/6] Planning {duration} simulation seconds...", flush=True)
    while cursor < end:
        stop = min(cursor + timedelta(seconds=60), end)
        batch_started = perf_counter()
        print(
            f"  {int((cursor - start).total_seconds())}–"
            f"{int((stop - start).total_seconds())} / {duration} simulation s...",
            end=" ", flush=True,
        )
        # Consume the returned iterators to carry out each planning request.
        list(pc.generate_route_plans(start=cursor, end=stop))
        list(pc.generate_link_plans(start=cursor, end=stop))
        cursor = stop
        print(f"done ({perf_counter() - batch_started:.1f}s elapsed)", flush=True)

    print("[3/5] Saving logical plans...", flush=True)
    logical = output / "plans/logical"
    save_plans(logical / "base_link.plan", link.base_plans)
    save_plans(logical / "execution_link.plan", link.execution_plans)
    save_plans(logical / "base_route.plan", network.base_plans)
    save_plans(logical / "delivery_route.plan", network.delivery_plans)

    print("[4/5] Compiling and saving BPF plans...", flush=True)
    # The anchor is fixed once here and the NAT point is derived from it, so the
    # translation follows the plan's own notion of where the zone is anchored.
    associations = dict(network.routing_model.ground_station_associations(scene))
    zone = scene.data["experiment"]["zone"]
    anchor = associations[zone][0]
    nat = ()
    if NAT_PREFIX:
        egress = NAT_EGRESS or "access{}".format(
            [station.node_id for station in scene.get_ground_stations()].index(anchor))
        nat = ({"node": anchor, "source": NAT_PREFIX, "egress": egress, "backend": NAT_BACKEND},)
    compiler = PlanCompiler(output / "seed/deployment", forwarding_backend="bpf",
                            nat_translations=nat)
    compiled = compiler.compile_plans(link_plans=link.execution_plans, route_plans=network.delivery_plans)
    save_plans(output / "plans/physical/bpf.plan", compiled)
    (output / "plans/physical/nat.json").write_text(json.dumps(
        {"zone": zone, "anchor": anchor, "translations": list(nat)}, indent=2) + "\n")

    # Optional display data. Reopening views later never calls the models.
    print("[5/5] Saving observation data and experiment settings...", flush=True)
    save_context(
        output / "observations/plans.json", physical, position_file=output / "observations/map-positions.json",
        link_plans=[*link.base_plans, *link.execution_plans],
        route_plans=[*network.base_plans, *network.delivery_plans],
        link_evaluations=link_evaluations, route_evaluations=route_evaluations,
        physical_times=[plan.start_time for plan in link.base_plans],
        position_times=[start + timedelta(seconds=value) for value in range(0, duration + 6, 5)],
    )
    save_configuration(output, pc, duration, route_evaluations)
    if os.environ.get("SKYSEED_AGENTS", "1") == "1":
        # 205 documents: one per satellite, one per GS, and the terminal.  They
        # are derived from the compiled plan, never from plan labels.
        print("[+] Writing per-node agent configuration...", flush=True)
        generated = full_configs(scene, output)
        manifest = save_configs(output, generated)
        print("      {} configs -> {}".format(
            len(generated["configs"]), manifest), flush=True)
    print(
        f"Finished in {perf_counter() - started:.1f}s. "
        f"Plans saved: {output / 'plans'}; run view.py to inspect them.",
        flush=True,
    )
