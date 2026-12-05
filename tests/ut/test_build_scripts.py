"""Guards on the generated node scripts.

Two settings in these scripts are easy to lose in a refactor and very hard to
diagnose in a running network:

* ``rp_filter`` must be off on every forwarding node, otherwise the satellite
  silently drops the UT's first packet (its source address is not routable by
  design);
* ``platform_labels`` and per-interface ``mpls input`` must be set before any
  label route is installed.
"""

from __future__ import annotations

from skyseed.ut.build import _script


def test_forwarding_script_disables_reverse_path_filtering():
    text = _script(["access1"], ["ip route replace default via 172.31.0.254"], mpls=True)
    assert "rp_filter" in text
    assert "echo 0" in text
    assert "ip_forward=1" in text


def test_mpls_script_sets_platform_labels_and_input_before_routes():
    text = _script(["backbone"], ["ip -f mpls route replace 1000 dev lo"], mpls=True)
    assert "platform_labels" in text
    assert "net/mpls/conf" in text
    # Setting the label space must come before the first label route.
    assert text.index("platform_labels") < text.index("ip -f mpls route replace")


def test_script_without_mpls_still_disables_rp_filter_but_sets_no_labels():
    text = _script(["ground1"], ["ip route replace 10.64.1.10/32 via 10.9.0.254"], mpls=False)
    assert "rp_filter" in text
    assert "platform_labels" not in text


def test_script_waits_for_every_named_device():
    text = _script(["access1", "backbone"], ["true"], mpls=False)
    for device in ("access1", "backbone"):
        assert "ip link show {}".format(device) in text
