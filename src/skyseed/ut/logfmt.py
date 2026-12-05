"""One log line format for all three agents.

``<ISO8601> <agent> <ut_id> <handover> <type> <detail>``

Everything goes to stdout so ``docker compose logs -t`` adds its own
timestamp and the three agents can be interleaved with one grep.  The format is
defined here, not in each agent, because a diverging format is exactly what
makes a distributed handover hard to read after the fact.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone


def stamp(moment: float | None = None) -> str:
    """ISO-8601 with milliseconds, in local time."""
    value = time.time() if moment is None else moment
    return datetime.fromtimestamp(value, tz=timezone.utc).astimezone().isoformat(
        timespec="milliseconds")


def line(agent: str, ut: str | None, handover: str | None, event: str,
         detail: str = "", moment: float | None = None) -> str:
    """Render one log line.  Missing identifiers become ``-``."""
    return "{} {} {} {} {} {}".format(
        stamp(moment),
        agent,
        ut or "-",
        handover or "-",
        event,
        detail,
    ).rstrip()
