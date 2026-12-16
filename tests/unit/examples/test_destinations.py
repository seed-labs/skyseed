"""V13/V14 static destinations: single- and multi-homed prefixes."""

from __future__ import annotations

from pathlib import Path

import pytest

from experiment.ut.destinations import classification, latency_map, validate_destinations
from experiment.ut.experiment_config import load_experiment_config

ROOT = Path(__file__).resolve().parents[3]


def test_20zone_destination_table_is_single_and_multi_homed():
    config = load_experiment_config(
        ROOT / "examples/s4_handover/experiment-s5-20zone-destinations.yaml")
    table = config["destinations"]
    summary = classification(table)
    assert summary["total"] == 4
    assert summary["single_hosted"] == 3
    assert summary["multi_hosted"] == 1
    assert summary["multi_hosted_prefixes"] == ["10.170.0.10/32"]
    for entry in table:
        assert entry["prefix"].endswith("/32")
        assert entry["multi_hosted"] == (len(entry["hosts"]) > 1)
        latencies = [host["latency_ms"] for host in entry["hosts"]]
        assert latencies == sorted(latencies)
        assert all(host["gs"].startswith("starlink-gateway-") for host in entry["hosts"])
    table_map = latency_map(table)
    assert table_map["10.170.0.10/32"] == {
        "starlink-gateway-ba263972df57": 4.0,
        "starlink-gateway-043377894d8f": 9.0,
        "starlink-gateway-6be24a15fc6d": 14.0,
    }


def test_bad_destination_tables_are_rejected():
    with pytest.raises(ValueError):
        validate_destinations("not a list")
    with pytest.raises(ValueError):
        validate_destinations([{"prefix": "10.0.0.1/32"}])
    with pytest.raises(ValueError):
        validate_destinations([{"prefix": "10.0.0.1/32", "hosts": []}])
    with pytest.raises(ValueError):
        validate_destinations([{"prefix": "10.0.0.1/32", "hosts": [
            {"gs": "g1", "latency_ms": 1}, {"gs": "g1", "latency_ms": 2}]}])
    with pytest.raises(ValueError):
        validate_destinations([{"prefix": "10.0.0.1/32", "hosts": [{"gs": "g1"}]}])
    with pytest.raises(ValueError):
        validate_destinations([
            {"prefix": "10.0.0.1/32", "hosts": [{"gs": "g1", "latency_ms": 1}]},
            {"prefix": "10.0.0.1/32", "hosts": [{"gs": "g2", "latency_ms": 1}]},
        ])
