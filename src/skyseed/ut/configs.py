"""Agent configuration, generated once at build time.

Three rules that are easy to get wrong and expensive to debug, so they are
enforced here rather than in prose:

* **one HMAC key** shared by UT, satellites and GS — generated once per build;
* **labels indexed by** ``(ut_id, sat_id, direction)`` with a conflict check, so
  two satellites can never be handed the same downlink label;
* **no absolute instants** — ``activate_at`` is decided by the GS at runtime and
  travels in the permit.  The config only carries relative values
  (``grace_seconds``, ``decision_margin``, ...).
"""

from __future__ import annotations

import secrets
from typing import Any

from .config import Scenario
from .mpls import LabelPlan

DOWN = "down"
UP = "up"

# One control port per role.  Fixed rather than random so a hand-written
# `docker exec ... nc -u` can reach an agent while debugging.
UT_CONTROL_PORT = 9101
GS_CONTROL_PORT = 9100
AGENT_CONTROL_PORT = 9102


def new_key() -> str:
    """One shared secret per build; 32 bytes is plenty for HMAC-SHA256."""
    return secrets.token_hex(32)


def label_index(ut_id: str, plan: LabelPlan) -> dict[tuple[str, str, str], int]:
    """``(ut_id, sat_id, direction) -> label`` with a conflict check.

    Downlink labels live in the GS's label space, so two satellites must not
    share one.  The uplink label is pushed by every satellite towards the GS
    and is deliberately shared — it is the same FEC.
    """
    index: dict[tuple[str, str, str], int] = {}
    seen: dict[int, str] = {}
    for satellite, label in plan.download.items():
        if label in seen:
            raise ValueError(
                "downlink label {} used by both {} and {} — labels are local to the "
                "GS, so they must be unique per satellite".format(
                    label, seen[label], satellite))
        seen[label] = satellite
        index[(ut_id, satellite, DOWN)] = label
    if plan.upload in seen:
        raise ValueError(
            "uplink label {} collides with the downlink label of {} — the GS keeps "
            "both in one label space".format(plan.upload, seen[plan.upload]))
    for satellite in plan.download:
        index[(ut_id, satellite, UP)] = plan.upload
    return index


def ut_config(scenario: Scenario, *, key: str, control_port: int = UT_CONTROL_PORT,
              retry_interval: float = 2.0,
              zone_point: tuple[float, float] | None = None,
              orbits: dict[str, dict] | None = None,
              min_elevation_deg: float = 5.0,
              hysteresis_deg: float = 2.0,
              assignment_interval_s: float = 5.0,
              leased_address: bool = False) -> dict[str, Any]:
    ut = scenario.ut
    config = {
        "role": "ut",
        "ut_id": ut.node_id,
        "zone": "zone-a",
        "key": key,
        # With a lease the terminal has no address until the anchor GS offers
        # one, so the static value is a placeholder rather than a source address.
        "control_address": None if leased_address else ut.service_address,
        "leased_address": leased_address,
        "control_port": control_port,
        "default_satellite": ut.default_satellite,
        "service_iface": "svc",
        "gs_control": [scenario.backbone.gs_address, GS_CONTROL_PORT],
        "retry_interval": retry_interval,
        # F2: how long to wait for a usable PREPARED before staying on S_cur.
        "prepare_timeout": 2.0,
        # M1 has no P&C service: the planner can still force a target here.
        # It is now a *manual override*; the assignment layer is the default.
        "plan_file": "/tmp/handover_target",
        "links": {
            link.satellite: {
                "iface": link.network,
                "address": link.ut_address,
                "gateway": link.satellite_address,
            }
            for link in ut.links
        },
    }
    if zone_point is not None:
        config["zone_point"] = {"lat": zone_point[0], "lon": zone_point[1]}
    if orbits:
        config["orbits"] = orbits
        config["assignment"] = {
            "min_elevation_deg": min_elevation_deg,
            "hysteresis_deg": hysteresis_deg,
            "interval_s": assignment_interval_s,
        }
    return config


def gs_config(scenario: Scenario, plan: LabelPlan, *, key: str,
              control_port: int = GS_CONTROL_PORT,
              handover_lead: float = 3.0, decision_margin: float = 0.2,
              lease_seconds: int = 60, address_pool: dict | None = None) -> dict[str, Any]:
    config = {
        "role": "gs",
        "gs_id": scenario.anchor,
        "key": key,
        "control_address": scenario.backbone.gs_address,
        "control_port": control_port,
        # Relative values only: activate_at is decided per handover.
        "grace_seconds": 1.0,
        "decision_margin": decision_margin,
        "handover_lead": handover_lead,
        "lease_seconds": lease_seconds,
        "backbone_iface": "backbone",
        # The anchor is pinned for the run: handover moves the label, never
        # the GS.  The agents assert this rather than rediscovering it.
        "stable_ground_link": scenario.stable_ground_link,
        "anchor": {"gs_id": scenario.anchor, "ground_address": scenario.ground.gs_address,
                   "nat_source": scenario.nat_source},
        "initial_satellite": scenario.ut.default_satellite,
        "service_addresses": {scenario.ut.node_id: scenario.ut.service_address},
        "satellites": {
            satellite: {
                "backbone": address,
                "label": plan.download[satellite],
                "control": [address, AGENT_CONTROL_PORT],
            }
            for satellite, address in scenario.backbone.satellite_addresses.items()
        },
    }
    if address_pool is not None:
        # The anchor leases terminal addresses from this pool; the static map
        # above stays as the fallback for scenarios without a pool.
        config["address_pool"] = dict(address_pool)
    return config


def satellite_config(scenario: Scenario, plan: LabelPlan, satellite: str, *,
                     key: str, control_port: int = AGENT_CONTROL_PORT) -> dict[str, Any]:
    return {
        "role": "satellite",
        "sat_id": satellite,
        "key": key,
        "control_address": scenario.backbone.satellite_addresses[satellite],
        "control_port": control_port,
        "label": plan.download[satellite],
        "uplink_label": plan.upload,
        "gs_control": [scenario.backbone.gs_address, GS_CONTROL_PORT],
        "ut_control_port": UT_CONTROL_PORT,
        "grace_seconds": 1.0,
        "cancelled_ttl": 120,
        "probe_timeout": 0.3,
        "access": {
            link.network: link.prefix
            for link in scenario.ut.links
            if link.satellite == satellite
        },
        # The satellite's own address per link, reported back in PREPARED.
        "addresses": {
            link.network: link.satellite_address
            for link in scenario.ut.links
            if link.satellite == satellite
        },
    }


def _corrupt(key: str) -> str:
    """Flip the last hex digit — a one-character key drift between nodes."""
    return key[:-1] + ("0" if key[-1] != "0" else "1")


def build_configs(scenario: Scenario, plan: LabelPlan, *, key: str | None = None,
                  corrupt_key_for=(),
                  zone_point: tuple[float, float] | None = None,
                  orbits: dict[str, dict] | None = None,
                  min_elevation_deg: float = 5.0,
                  hysteresis_deg: float = 2.0,
                  assignment_interval_s: float = 5.0,
                  address_pool: dict | None = None) -> dict[str, Any]:
    """All agent configs for one build, sharing one key and one label index.

    ``corrupt_key_for`` is a fault-injection hook: these satellites get a key
    that differs by one character, so their signature verification fails while
    the GS keeps signing normally.  That is the realistic "config drift" case —
    the signer never knows, only the verifier can detect it.

    ``zone_point``/``orbits`` enable seam ①: the UT then derives its serving
    satellite from elevation instead of waiting for a script.
    """
    shared_key = key or new_key()
    broken = set(corrupt_key_for)
    index = label_index(scenario.ut.node_id, plan)
    return {
        "key": shared_key,
        "labels": {"{} {} {}".format(*triple): label
                   for triple, label in sorted(index.items())},
        "ut": ut_config(scenario, key=shared_key, zone_point=zone_point,
                        orbits=orbits, min_elevation_deg=min_elevation_deg,
                        hysteresis_deg=hysteresis_deg,
                        assignment_interval_s=assignment_interval_s,
                        leased_address=address_pool is not None),
        "gs": gs_config(scenario, plan, key=shared_key, address_pool=address_pool),
        "satellites": {
            satellite: satellite_config(
                scenario, plan, satellite,
                key=_corrupt(shared_key) if satellite in broken else shared_key)
            for satellite in plan.download
        },
    }
