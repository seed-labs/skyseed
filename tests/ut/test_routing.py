"""Seam ②: paths carry a label stack even when it is one deep."""

from __future__ import annotations

from skyseed.ut.routing import MplsPath, StaticGZRouter

BACKBONE = "backbone"


def router() -> StaticGZRouter:
    return StaticGZRouter(
        links={
            "gs": {"s1": (BACKBONE, "10.2.0.11"), "s2": (BACKBONE, "10.2.0.12")},
            "s1": {"gs": (BACKBONE, "10.2.0.254"), "s2": (BACKBONE, "10.2.0.12")},
            "s2": {"gs": (BACKBONE, "10.2.0.254"), "s1": (BACKBONE, "10.2.0.11")},
        },
        labels={"s1": 1000, "s2": 1001},
    )


def test_direct_path_pushes_the_destination_label():
    path = router().mpls_path("gs", "s2")
    assert path == MplsPath(egress=BACKBONE, next_hop="10.2.0.12", labels=(1001,))
    assert path.stack_depth == 1


def test_multi_hop_path_returns_the_first_hop_and_the_destination_label():
    # gs -> s1 -> s2: egress is towards s1, but the label is s2's.
    path = router().mpls_path("gs", "s2")
    assert path.next_hop == "10.2.0.12"
    assert path.labels == (1001,)


def test_unreachable_destination_has_no_path():
    isolated = StaticGZRouter(links={"gs": {}}, labels={"s1": 1000})
    assert isolated.mpls_path("gs", "s1") is None


def test_unknown_source_has_no_path():
    assert router().mpls_path("nowhere", "s2") is None


def test_self_path_is_local_delivery():
    path = router().mpls_path("gs", "gs")
    assert path.egress == "lo" and path.next_hop is None and path.labels == ()


def test_a_destination_without_a_label_is_reached_by_plain_ip():
    plain = StaticGZRouter(links={"gs": {"gr": ("ground1", "10.9.0.253")}}, labels={})
    path = plain.mpls_path("gs", "gr")
    assert path.labels == ()
    assert path.next_hop == "10.9.0.253"


def test_stack_shape_is_already_multi_label_ready():
    stacked = MplsPath(egress=BACKBONE, next_hop="10.2.0.12", labels=(2001, 3002))
    assert stacked.stack_depth == 2
    assert stacked.labels[0] == 2001          # outermost first
