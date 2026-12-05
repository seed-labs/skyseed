"""UT access scenario descriptions.

Everything here is plain data: the builder turns it into SEED nodes, and the
handover helpers turn it into the two configuration changes a satellite switch
requires.  No SEED or Docker import lives in this module on purpose, so the
scenario can be described and unit-tested without an emulator.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field


@dataclass(frozen=True)
class AccessLink:
    """One radio link between the UT and one satellite.

    The UT keeps every link configured at all times; only its default route
    decides which one is in use.  That is what makes the switch a single route
    change instead of a link teardown.
    """

    satellite: str
    network: str
    prefix: str
    ut_address: str
    satellite_address: str


@dataclass(frozen=True)
class UTConfig:
    """A user terminal with a stable service address."""

    node_id: str
    service_address: str
    links: tuple[AccessLink, ...]
    default_satellite: str

    def link_for(self, satellite: str) -> AccessLink:
        for link in self.links:
            if link.satellite == satellite:
                return link
        raise KeyError("no access link to {}".format(satellite))

    @property
    def satellites(self) -> tuple[str, ...]:
        return tuple(link.satellite for link in self.links)


@dataclass(frozen=True)
class BackboneConfig:
    """The MPLS domain that carries UT traffic between satellites and the GS."""

    network: str
    prefix: str
    gs_address: str
    satellite_addresses: dict[str, str] = field(default_factory=dict)

    def address_of(self, satellite: str) -> str:
        return self.satellite_addresses[satellite]


@dataclass(frozen=True)
class GroundConfig:
    """The ground Internet side: GS -> router -> server.

    Two subnets so the server really sits behind a router rather than being
    directly attached to the GS.
    """

    network: str
    prefix: str
    gs_address: str
    router_address: str
    server_network: str
    server_prefix: str
    server_gateway: str
    server_name: str
    server_address: str
    server_port: int = 23
    #: Identity of the anchoring GS.  Named rather than implied so a second GS
    #: cannot silently start anchoring the same zone.
    gs_id: str = "gs1"


@dataclass(frozen=True)
class Scenario:
    """The whole UT access scenario."""

    ut: UTConfig
    backbone: BackboneConfig
    ground: GroundConfig
    uplink_label: int = 2000
    #: One GS anchors this zone for the whole run: a handover changes the
    #: serving satellite, never the anchor.  Pinning the anchor keeps the
    #: ground side from having to re-learn where a zone lives, and it is the
    #: precondition for putting the NAT translator on a single node.
    stable_ground_link: bool = True
    #: Source prefix the anchor GS masquerades towards the ground side.
    #: ``None`` disables NAT, which then requires the ground network to route
    #: every UT service address back into the backbone.
    nat_source: str | None = None

    def __post_init__(self) -> None:
        if not self.ut.links:
            raise ValueError("a UT needs at least one access link")
        unknown = set(self.ut.satellites) - set(self.backbone.satellite_addresses)
        if unknown:
            raise ValueError("satellites missing a backbone address: {}".format(sorted(unknown)))
        if self.nat_source is not None:
            source = ipaddress.IPv4Network(self.nat_source, strict=False)
            address = ipaddress.IPv4Address(self.ut.service_address)
            if address not in source:
                # A service address outside the translated prefix keeps the
                # server answering an address it has no route to; the session
                # then dies after the first reply, far from the real cause.
                raise ValueError(
                    "UT service address {} is outside nat_source {}; the GS would not "
                    "translate it".format(self.ut.service_address, self.nat_source))

    @property
    def anchor(self) -> str:
        """The GS that anchors this zone; stable for the whole scenario."""
        return self.ground.gs_id

    @property
    def translated(self) -> bool:
        """Whether the ground side reaches the UT only through the GS."""
        return self.nat_source is not None

