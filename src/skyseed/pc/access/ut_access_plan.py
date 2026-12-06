"""Registration inputs: where a terminal starts and how it is addressed.

An access plan is *data for the UT and GS agents*, not a forwarding rule.  It
fixes the identity (service address), the point-to-point /30 the attachment will
create, the satellite P&C selected at the start instant, and the GS control
endpoint.  It exists so neither end computes ephemerides or invents an address:
the trailer is registered on a satellite the planner chose, and the business IP
is configured only after the GS confirms it.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from math import isfinite

# The GS agent's UDP port.  Fixed rather than random so a manual
# ``docker exec ... nc -u`` can reach it while debugging.
GS_CONTROL_PORT = 9100


def _ipv4(value, field):
    try:
        address = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, TypeError):
        raise ValueError(f"{field} must be a bare IPv4 address, got {value!r}") from None
    if str(address) != str(value):
        raise ValueError(f"{field} must be a canonical bare address, got {value!r}")
    return str(address)


@dataclass(frozen=True, slots=True)
class UtAccessPlan:
    """One terminal's registration input; immutable, like every other plan record."""

    ut_id: str
    zone: str
    ut_lat: float
    ut_lon: float
    elevation_m: float
    service_address: str
    access_prefix: str
    ut_access_address: str
    satellite_access_address: str
    initial_satellite: str
    gs_control: tuple[str, int]

    def __post_init__(self):
        for field in ("ut_id", "zone", "initial_satellite"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a nonempty string")
        for field, limit in (("ut_lat", 90.0), ("ut_lon", 180.0)):
            value = getattr(self, field)
            if isinstance(value, bool) or not isfinite(float(value)) or abs(float(value)) > limit:
                raise ValueError(f"{field} must be a number in [-{limit:g}, {limit:g}], got {value!r}")
            object.__setattr__(self, field, float(value))
        if isinstance(self.elevation_m, bool) or not isfinite(float(self.elevation_m)):
            raise ValueError(f"elevation_m must be a finite number, got {self.elevation_m!r}")
        object.__setattr__(self, "elevation_m", float(self.elevation_m))

        network = ipaddress.IPv4Network(str(self.access_prefix), strict=False)
        object.__setattr__(self, "access_prefix", str(network))
        service = _ipv4(self.service_address, "service_address")
        ut_access = _ipv4(self.ut_access_address, "ut_access_address")
        satellite_access = _ipv4(self.satellite_access_address, "satellite_access_address")
        object.__setattr__(self, "service_address", service)
        object.__setattr__(self, "ut_access_address", ut_access)
        object.__setattr__(self, "satellite_access_address", satellite_access)
        if network.prefixlen != 30:
            raise ValueError(f"access_prefix must be a /30, got {network}")
        for name, address in (("ut_access_address", ut_access),
                              ("satellite_access_address", satellite_access)):
            if ipaddress.IPv4Address(address) not in network:
                raise ValueError(f"{name} {address} lies outside access_prefix {network}")
        if ut_access == satellite_access:
            raise ValueError("ut_access_address and satellite_access_address must differ")

        control = tuple(self.gs_control)
        if len(control) != 2:
            raise ValueError("gs_control must be [address, port]")
        address, port = control
        _ipv4(address, "gs_control[0]")
        if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            raise ValueError(f"gs_control[1] must be a TCP/UDP port, got {port!r}")
        object.__setattr__(self, "gs_control", (str(address), int(port)))

    @property
    def service_cidr(self) -> str:
        return f"{self.service_address}/32"

    @property
    def ut_access_cidr(self) -> str:
        return f"{self.ut_access_address}/{ipaddress.IPv4Network(self.access_prefix).prefixlen}"

    @property
    def satellite_access_cidr(self) -> str:
        return f"{self.satellite_access_address}/{ipaddress.IPv4Network(self.access_prefix).prefixlen}"
