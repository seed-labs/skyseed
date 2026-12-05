#!/usr/bin/env python3
"""Print the commands that switch the UT to another satellite.

Used by ``demo.sh`` so the topology knowledge stays in one place:

    python3 handover_cli.py --to s2 | sh
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from build_network import LABELS, SCENARIO
from skyseed.ut.handover import describe, handover_commands

# Node role -> generated compose service name.
SERVICE = {"ut": "hnode_2_ut1", "gs": "rnode_2_gs"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--to", help="target satellite, e.g. s2 (required unless --show-labels)")
    parser.add_argument("--project", default="ut", help="docker compose project name")
    parser.add_argument("--explain", action="store_true", help="print a comment line")
    parser.add_argument(
        "--order", choices=["ut-first", "gs-first"], default="ut-first",
        help="which side changes first; it decides the loss direction")
    parser.add_argument("--show-labels", action="store_true",
                        help="print 'satellite label' pairs and exit")
    args = parser.parse_args()

    if args.show_labels:
        for satellite, label in LABELS.download.items():
            print("{} {}".format(satellite, label))
        return 0

    if not args.to:
        parser.error("--to is required unless --show-labels is given")

    commands = handover_commands(SCENARIO, LABELS, args.to)
    if args.explain:
        print("# " + describe(SCENARIO, LABELS, args.to))
    roles = ("ut", "gs") if args.order == "ut-first" else ("gs", "ut")
    for role in roles:
        for command in commands[role]:
            print("docker compose -p {} exec -T {} {}".format(
                args.project, SERVICE[role], command))
    return 0


if __name__ == "__main__":
    sys.exit(main())
