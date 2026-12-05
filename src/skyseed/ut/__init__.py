"""UT access: scenario description, label plan, handover helpers.

Importing this package does not import SEED.  The builder lives in
``skyseed.ut.build`` and is imported explicitly, so scenario data and the
handover helpers can be used (and tested) without an emulator.
"""

from .config import AccessLink, BackboneConfig, GroundConfig, Scenario, UTConfig
from .handover import describe, gs_commands, handover_commands, ut_commands
from .mpls import LabelPlan, LabelPool, plan_labels

__all__ = [
    "AccessLink",
    "BackboneConfig",
    "GroundConfig",
    "LabelPlan",
    "LabelPool",
    "Scenario",
    "UTConfig",
    "describe",
    "gs_commands",
    "handover_commands",
    "plan_labels",
    "ut_commands",
]
