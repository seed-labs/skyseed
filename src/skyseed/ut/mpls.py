"""Label allocation for the UT access model.

Two directions, two meanings:

* downlink (ground -> UT): the label tells the GS which satellite currently
  serves the UT.  Changing this label is the whole handover on the network
  side.
* uplink (UT -> ground): the label tells the backbone which GS anchors the
  UT's zone.  With one anchor GS it is a single label, but the shape is kept
  so a second GS can be added without redesigning the ingress rules.

Labels are local to each node, so a global pool with a stable name -> number
map keeps the generated configurations readable and collision-free.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LabelPlan:
    """Labels for one scenario."""

    download: dict[str, int]
    upload: int

    def for_satellite(self, satellite: str) -> int:
        return self.download[satellite]


class LabelPool:
    """Allocate sequential labels from a base, refusing duplicates.

    The base is intentionally far above LDP's dynamic range (which starts at
    16 and, as measured on B34, stayed below 100 for a transit AS).  Callers
    that also run LDP must keep that guard.
    """

    def __init__(self, start: int = 1000) -> None:
        if start < 16:
            raise ValueError("label pool must start above the reserved range")
        self._next = start
        self._allocated: dict[str, int] = {}

    def allocate(self, key: str) -> int:
        if key in self._allocated:
            return self._allocated[key]
        label = self._next
        self._next += 1
        self._allocated[key] = label
        return label

    @property
    def allocated(self) -> dict[str, int]:
        return dict(self._allocated)


def plan_labels(satellites, upload_base: int = 2000) -> LabelPlan:
    """Give every satellite a downlink label and the scenario one uplink label."""
    if not satellites:
        raise ValueError("at least one satellite is required")
    pool = LabelPool()
    download = {satellite: pool.allocate("down:" + satellite) for satellite in satellites}
    # The uplink label sits in a separate range so a reader can tell the two
    # directions apart in a capture or a dump.
    upload = max(upload_base, pool._next + 1)
    return LabelPlan(download=download, upload=upload)
