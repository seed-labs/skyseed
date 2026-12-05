"""Satellite geometry: where a satellite is and whether you can see it.

Everything here is plain ``math`` on a spherical Earth.  That is deliberate:
the numbers only drive *which satellite is chosen*, and a spherical model is
accurate enough for elevation while keeping the module dependency-free and
trivially testable.

Two things the rest of the system needs:

* the **sub-satellite point** over time (so the demo can watch coverage move);
* the **elevation** from a fixed point (so the assignment can prefer the
  highest satellite and declare "no service" when none is above the mask).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

EARTH_RADIUS_KM = 6371.0


@dataclass(frozen=True)
class LatLon:
    """A point on the Earth's surface, degrees."""

    lat: float
    lon: float


@dataclass(frozen=True)
class Satellite:
    """A circular orbit, described by the parameters that matter here.

    ``raan`` (right ascension of the ascending node) and ``phase0`` are degrees;
    ``period_s`` is the orbital period.  Inclination 0 means an equatorial
    orbit, which is the easiest to reason about in a demo.
    """

    name: str
    altitude_km: float
    inclination_deg: float
    period_s: float
    phase0_deg: float = 0.0
    raan_deg: float = 0.0

    def position(self, when: float) -> tuple[float, float, float]:
        """ECEF position at ``when`` seconds (spherical Earth)."""
        return ecef_of(self.subpoint(when), self.altitude_km)

    def subpoint(self, when: float) -> LatLon:
        """Sub-satellite point at ``when`` seconds."""
        inclination = math.radians(self.inclination_deg)
        argument = math.radians(self.phase0_deg) + 2.0 * math.pi * (when / self.period_s)
        lat = math.asin(math.sin(inclination) * math.sin(argument))
        lon = math.radians(self.raan_deg) + math.atan2(
            math.cos(inclination) * math.sin(argument), math.cos(argument))
        return LatLon(math.degrees(lat), _wrap_degrees(math.degrees(lon)))


def _wrap_degrees(value: float) -> float:
    """Normalise a longitude into (-180, 180]."""
    wrapped = (value + 180.0) % 360.0 - 180.0
    return 180.0 if wrapped == -180.0 else wrapped


def ecef_of(point: LatLon, altitude_km: float = 0.0) -> tuple[float, float, float]:
    """Latitude/longitude/altitude to ECEF kilometres."""
    radius = EARTH_RADIUS_KM + altitude_km
    lat = math.radians(point.lat)
    lon = math.radians(point.lon)
    return (
        radius * math.cos(lat) * math.cos(lon),
        radius * math.cos(lat) * math.sin(lon),
        radius * math.sin(lat),
    )


def distance_km(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    """Straight-line distance between two ECEF points."""
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def elevation_deg(observer: LatLon, target: tuple[float, float, float],
                  observer_altitude_km: float = 0.0) -> float:
    """Angle above the local horizon, degrees (90 = directly overhead).

    Degenerate case: a target at the observer position returns 90.
    """
    origin = ecef_of(observer, observer_altitude_km)
    to_target = tuple(t - o for t, o in zip(target, origin))
    length = math.sqrt(sum(component ** 2 for component in to_target))
    if length == 0:
        return 90.0
    origin_length = math.sqrt(sum(component ** 2 for component in origin))
    up = tuple(component / origin_length for component in origin)
    sine = sum(t * u for t, u in zip(to_target, up)) / length
    return math.degrees(math.asin(max(-1.0, min(1.0, sine))))


def slant_range_km(observer: LatLon, target: tuple[float, float, float],
                   observer_altitude_km: float = 0.0) -> float:
    """Distance from the observer to the target, kilometres."""
    return distance_km(ecef_of(observer, observer_altitude_km), target)
