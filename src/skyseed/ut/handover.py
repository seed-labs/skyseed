"""The two configuration changes a satellite switch consists of.

A handover in this model is deliberately small:

1. the UT points its default route at the new satellite's access address;
2. the GS pushes a different label for the UT's /32.

Everything else — the UT's service address, the TCP connection, the ground
side — stays untouched.  Keeping this as data (commands per node) means the
same code drives the demo and, later, the Runner's scheduled updates.
"""

from __future__ import annotations

from .config import Scenario
from .mpls import LabelPlan


def ut_commands(scenario: Scenario, satellite: str) -> list[str]:
    """Point the UT's default route at one access link."""
    link = scenario.ut.link_for(satellite)
    return [
        "ip route replace default via {} dev {} src {}".format(
            link.satellite_address, link.network, scenario.ut.service_address),
    ]


def gs_commands(scenario: Scenario, labels: LabelPlan, satellite: str) -> list[str]:
    """Make the GS send the UT's traffic to one satellite.

    The prefix is the UT's /32, so the ground side may keep routing the
    service address toward the GS unchanged.
    """
    label = labels.for_satellite(satellite)
    return [
        "ip route replace {}/32 encap mpls {} via {} dev {}".format(
            scenario.ut.service_address,
            label,
            scenario.backbone.address_of(satellite),
            scenario.backbone.network,
        ),
    ]


def handover_commands(scenario: Scenario, labels: LabelPlan, satellite: str) -> dict[str, list[str]]:
    """All commands for switching to ``satellite``, keyed by node role."""
    return {
        "ut": ut_commands(scenario, satellite),
        "gs": gs_commands(scenario, labels, satellite),
    }


def describe(scenario: Scenario, labels: LabelPlan, satellite: str) -> str:
    """One-line summary, used by the demo log and by tests."""
    link = scenario.ut.link_for(satellite)
    return "switch to {sat}: UT default -> {addr} dev {dev}; GS label -> {label}".format(
        sat=satellite,
        addr=link.satellite_address,
        dev=link.network,
        label=labels.for_satellite(satellite),
    )
