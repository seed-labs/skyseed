"""The anchor GS leases terminal addresses (UPF-style), it does not read them.

The terminal has no address before registration, so the OFFER carries the lease;
the plan routes the whole pool by prefix, which is why a leased address needs no
new route.
"""

from __future__ import annotations

from skyseed.ut import protocol
from skyseed.ut.agents.gs_service import GSService


class FakeClock:
    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value


class FakeTimers:
    def call_at(self, when, action):
        pass

    def call_later(self, delay, action):
        pass

    def next_delay(self, default=0.5):
        return default


def config(pool=None):
    value = {
        "initial_satellite": "s1",
        "control_port": 9100,
        "backbone_iface": "backbone",
        "lease_seconds": 60,
        "grace_seconds": 1,
        "handover_lead": 3.0,
        "decision_margin": 0.2,
        "key": "k" * 64,
        "service_addresses": {"ut1": "10.64.1.10"},
        "satellites": {
            "s1": {"backbone": "10.2.0.11", "label": 1000, "control": ["10.2.0.11", 9102]},
            "s2": {"backbone": "10.2.0.12", "label": 1001, "control": ["10.2.0.12", 9102]},
        },
    }
    if pool is not None:
        value["address_pool"] = pool
    return value


def service(cfg):
    lines = []
    return GSService(cfg, None, FakeTimers(), clock=FakeClock(), log=lines.append), lines


def register(ut="ut1"):
    return {"type": protocol.REGISTER, "ut": ut, "attempt": 1, "handover": None,
            "payload": {"zone": "zone-a", "access_address": "172.31.0.2"}}


POOL = {"prefix": "192.0.2.0/24", "first": 10, "last": 250}


def test_a_terminal_is_leased_the_first_pool_address():
    gs, lines = service(config(POOL))
    offer = gs.on_register(register())
    assert offer["payload"]["service_address"] == "192.0.2.10"
    assert any("address_assigned" in line and "192.0.2.10" in line for line in lines)


def test_two_terminals_never_share_an_address():
    gs, _ = service(config(POOL))
    first = gs.on_register(register("ut1"))["payload"]["service_address"]
    second = gs.on_register(register("ut2"))["payload"]["service_address"]
    assert first == "192.0.2.10" and second == "192.0.2.11"


def test_a_retried_register_keeps_the_same_lease():
    gs, _ = service(config(POOL))
    first = gs.on_register(register())["payload"]["service_address"]
    again = gs.on_register(register())["payload"]["service_address"]
    assert again == first
    assert len(gs.leases) == 1, "a retry must not consume a second address"


def test_the_pool_range_is_respected():
    gs, _ = service(config({"prefix": "192.0.2.0/24", "first": 42, "last": 43}))
    assert gs.on_register(register("ut1"))["payload"]["service_address"] == "192.0.2.42"
    assert gs.on_register(register("ut2"))["payload"]["service_address"] == "192.0.2.43"


def test_an_exhausted_pool_fails_loudly():
    gs, _ = service(config({"prefix": "192.0.2.0/24", "first": 10, "last": 10}))
    gs.on_register(register("ut1"))
    try:
        gs.on_register(register("ut2"))
    except RuntimeError as error:
        assert "exhausted" in str(error)
    else:
        raise AssertionError("an exhausted pool must not hand out a duplicate address")


def test_without_a_pool_the_static_map_still_applies():
    gs, _ = service(config())
    assert gs.on_register(register())["payload"]["service_address"] == "10.64.1.10"
