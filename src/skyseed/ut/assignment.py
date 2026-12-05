"""Seam ① — which satellite serves a zone right now.

The interface is the point: the UT agent asks a provider instead of being told
by a script.  M1 ships one implementation, ``StaticZoneAssignment``, which picks
the visible satellite with the highest elevation at the zone's representative
point.  A later P&C can replace it without touching the agent.

``None`` is a **legal** answer: if nothing is above the elevation mask the zone
has no service, and pretending otherwise would hide a coverage gap.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

try:  # package context (tests)
    from .geometry import LatLon, Satellite, elevation_deg
except ImportError:  # container context: agents import modules flat
    from geometry import LatLon, Satellite, elevation_deg


class ServiceAssignmentProvider(Protocol):
    """What the UT agent needs from the assignment layer."""

    def serving_satellite(self, zone: str, when: float,
                          current: str | None = None) -> str | None:
        """Return the satellite serving ``zone`` at ``when``, or None."""


@dataclass
class StaticZoneAssignment:
    """Elevation-based assignment over fixed zone points.

    ``hysteresis_deg`` keeps the current satellite unless another one is better
    by at least that much.  Without it, two satellites at nearly equal elevation
    trade the zone back and forth every evaluation, and the handover protocol
    would be asked to move the session every few seconds for no reason.
    """

    zones: dict[str, LatLon]
    satellites: tuple[Satellite, ...]
    min_elevation_deg: float = 10.0
    hysteresis_deg: float = 2.0
    _cache: dict = field(default_factory=dict, repr=False)

    def elevations(self, zone: str, when: float) -> dict[str, float]:
        """Elevation of every satellite from the zone point, degrees."""
        point = self.zones[zone]
        return {satellite.name: elevation_deg(point, satellite.position(when))
                for satellite in self.satellites}

    def visible(self, zone: str, when: float) -> dict[str, float]:
        """Only the satellites above the mask."""
        return {name: value for name, value in self.elevations(zone, when).items()
                if value >= self.min_elevation_deg}

    def serving_satellite(self, zone: str, when: float,
                          current: str | None = None) -> str | None:
        if zone not in self.zones:
            raise KeyError("unknown zone: {}".format(zone))
        visible = self.visible(zone, when)
        if not visible:
            return None
        best = max(visible, key=visible.__getitem__)
        if current is None or current not in visible:
            return best
        # Stick with the current satellite unless the challenger is clearly better.
        if visible[best] - visible[current] >= self.hysteresis_deg:
            return best
        return current
