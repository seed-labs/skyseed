"""Geometry is the input that makes "the satellite changes" happen naturally."""

from __future__ import annotations

import math

import pytest

from skyseed.ut.geometry import (
    EARTH_RADIUS_KM,
    LatLon,
    Satellite,
    ecef_of,
    elevation_deg,
    slant_range_km,
    distance_km,
)


def test_ecef_of_the_origin_point():
    x, y, z = ecef_of(LatLon(0.0, 0.0))
    assert x == pytest.approx(EARTH_RADIUS_KM)
    assert y == pytest.approx(0.0)
    assert z == pytest.approx(0.0)


def test_ecef_of_the_north_pole():
    _x, _y, z = ecef_of(LatLon(90.0, 0.0))
    assert z == pytest.approx(EARTH_RADIUS_KM)


def test_altitude_moves_the_point_outward():
    ground = ecef_of(LatLon(10.0, 20.0))
    high = ecef_of(LatLon(10.0, 20.0), 550.0)
    assert distance_km(ground, high) == pytest.approx(550.0)


def test_satellite_directly_overhead_is_90_degrees():
    observer = LatLon(30.0, 120.0)
    target = ecef_of(observer, 550.0)
    assert elevation_deg(observer, target) == pytest.approx(90.0, abs=1e-6)


def test_satellite_on_the_horizon_is_near_zero():
    # A satellite 90 degrees of arc away sits on the geometric horizon.
    observer = LatLon(0.0, 0.0)
    horizon = ecef_of(LatLon(0.0, 89.0), 550.0)
    assert elevation_deg(observer, horizon) < 2.0


def test_satellite_on_the_far_side_is_below_the_horizon():
    observer = LatLon(0.0, 0.0)
    far_side = ecef_of(LatLon(0.0, 180.0), 550.0)
    assert elevation_deg(observer, far_side) < -30.0


def test_slant_range_overhead_is_the_altitude():
    observer = LatLon(0.0, 0.0)
    assert slant_range_km(observer, ecef_of(observer, 550.0)) == pytest.approx(550.0)


def test_equatorial_orbit_moves_east_along_the_equator():
    satellite = Satellite("s1", 550.0, 0.0, 6000.0)
    start = satellite.subpoint(0.0)
    quarter = satellite.subpoint(1500.0)          # a quarter period
    assert start.lat == pytest.approx(0.0, abs=1e-9)
    assert quarter.lat == pytest.approx(0.0, abs=1e-9)
    assert quarter.lon - start.lon == pytest.approx(90.0, abs=1e-6)


def test_longitude_wraps_into_a_sane_range():
    satellite = Satellite("s1", 550.0, 0.0, 6000.0, phase0_deg=270.0)
    for moment in (0.0, 1000.0, 3000.0, 5000.0):
        lon = satellite.subpoint(moment).lon
        assert -180.0 <= lon <= 180.0


def test_inclined_orbit_reaches_its_inclination():
    satellite = Satellite("s1", 550.0, 53.0, 5400.0)
    latitudes = [satellite.subpoint(moment).lat for moment in range(0, 5401, 90)]
    assert max(latitudes) == pytest.approx(53.0, abs=0.5)
    assert min(latitudes) == pytest.approx(-53.0, abs=0.5)


def test_a_satellite_passes_over_a_ground_point_once_per_orbit():
    """The point of the geometry: coverage changes with time, without scripted input."""
    observer = LatLon(0.0, 0.0)
    satellite = Satellite("s1", 550.0, 0.0, 6000.0)
    elevations = [elevation_deg(observer, satellite.position(moment))
                  for moment in range(0, 6001, 60)]
    assert max(elevations) > 89.0                 # passes overhead
    assert min(elevations) < -60.0                # and goes away
