from skyseed.ut.agents.gs_service import GSService


def test_explicit_per_ut_address_wins_over_shared_pool():
    service = object.__new__(GSService)
    service.config = {
        "service_addresses": {"ut2": "192.0.3.10"},
        "address_pool": {"prefix": "192.0.2.0/24", "first": 10, "last": 250},
    }
    service.leases = {}
    service.log = lambda *args, **kwargs: None
    assert service.allocate("ut2") == "192.0.3.10"
    assert service.leases["ut2"] == "192.0.3.10"
