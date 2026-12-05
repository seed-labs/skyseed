"""Seam ①: the zone's serving satellite follows geometry, not a script."""

from __future__ import annotations

import pytest

from skyseed.ut.assignment import StaticZoneAssignment
from skyseed.ut.geometry import LatLon, Satellite, elevation_deg

ZONE = "zone-a"
S1 = Satellite("s1", 550.0, 0.0, 6000.0, phase0_deg=10.0)
S2 = Satellite("s2", 550.0, 0.0, 6000.0, phase0_deg=-10.0)
FAR = Satellite("far", 550.0, 0.0, 6000.0, phase0_deg=180.0)


def assignment(satellites, **kwargs):
    return StaticZoneAssignment(zones={ZONE: LatLon(0.0, 0.0)},
                                satellites=tuple(satellites), **kwargs)


def test_the_highest_visible_satellite_serves_the_zone():
    layer = assignment([S1, S2])
    elevations = layer.elevations(ZONE, 0.0)
    best = max(elevations, key=elevations.__getitem__)
    assert layer.serving_satellite(ZONE, 0.0) == best


def test_no_visible_satellite_means_no_service():
    layer = assignment([FAR], min_elevation_deg=10.0)
    assert layer.visible(ZONE, 0.0) == {}
    assert layer.serving_satellite(ZONE, 0.0) is None


def test_hysteresis_keeps_the_current_satellite_when_tied():
    layer = assignment([S1, S2], hysteresis_deg=2.0)
    elevations = layer.elevations(ZONE, 0.0)
    assert elevations["s1"] == pytest.approx(elevations["s2"], abs=1e-6)
    chosen = layer.serving_satellite(ZONE, 0.0)
    other = "s2" if chosen == "s1" else "s1"
    # Equal elevation is inside the hysteresis band: stay where we are.
    assert layer.serving_satellite(ZONE, 0.0, current=other) == other


def test_without_hysteresis_the_best_wins_even_by_a_hair():
    layer = assignment([S1, S2], hysteresis_deg=0.0)
    chosen = layer.serving_satellite(ZONE, 0.0)
    other = "s2" if chosen == "s1" else "s1"
    assert layer.serving_satellite(ZONE, 0.0, current=other) == chosen


def test_the_current_satellite_is_abandoned_once_it_sets():
    layer = assignment([S1, S2], min_elevation_deg=10.0, hysteresis_deg=2.0)
    # 3/4 of an orbit later s1 is far below the horizon while s2 is rising.
    later = 4500.0
    visible = layer.visible(ZONE, later)
    if "s1" not in visible:
        assert layer.serving_satellite(ZONE, later, current="s1") != "s1"


def test_service_changes_over_time_without_any_script():
    """The demo's whole point: coverage moves, so the serving satellite moves."""
    layer = assignment([S1, S2], min_elevation_deg=5.0, hysteresis_deg=2.0)
    served = [layer.serving_satellite(ZONE, moment)
              for moment in range(0, 6001, 150)]
    assert len({name for name in served if name}) >= 2


def test_unknown_zone_is_an_error():
    layer = assignment([S1])
    with pytest.raises(KeyError):
        layer.serving_satellite("zone-x", 0.0)
