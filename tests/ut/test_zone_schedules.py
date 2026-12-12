from experiment.configuration import group_zone_schedules


def test_same_zone_schedules_are_shared():
    uts = [
        {"ut_id": "ut1", "zone": "zone-a"},
        {"ut_id": "ut2", "zone": "zone-a"},
    ]
    schedule = [{"seconds": 10.0, "node": "sat-1"}]
    grouped = group_zone_schedules(uts, {"ut1": schedule, "ut2": schedule})
    assert grouped == {"zone-a": schedule}


def test_different_same_zone_schedules_fail():
    import pytest
    uts = [
        {"ut_id": "ut1", "zone": "zone-a"},
        {"ut_id": "ut2", "zone": "zone-a"},
    ]
    with pytest.raises(ValueError):
        group_zone_schedules(uts, {
            "ut1": [{"seconds": 10.0, "node": "sat-1"}],
            "ut2": [{"seconds": 10.0, "node": "sat-2"}],
        })
