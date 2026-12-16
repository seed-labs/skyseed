"""Load and validate the single experiment.yaml used by scene/bootstrap/run."""
from __future__ import annotations

import ipaddress
import os
import random
from pathlib import Path

import yaml

try:
    from experiment.ut.destinations import validate_destinations
except ImportError:  # direct execution with the package directory on sys.path
    from destinations import validate_destinations

HERE = Path(__file__).resolve().parents[2]          # examples/s4_handover
ROOT = Path(__file__).resolve().parents[4]          # repository root
DEFAULT_LOCATIONS = [(26.2, -4.2), (40.0, -74.0), (35.6, 139.7)]
DEFAULTS = {
    "constellation": "S5",
    "num_uts": 1,
    "locations": None,
    "period_s": 300.0,
    "ut_pool": "192.0.2.0/22",
    "duration": 600,
    "require_distinct_anchors": True,
    "destinations": [],
}


def _config_path(path=None) -> Path | None:
    if path is not None:
        return Path(path)
    environment = os.environ.get("SKYSEED_EXPERIMENT")
    if environment:
        return Path(environment)
    for candidate in (ROOT / "experiment.yaml", HERE / "experiment.yaml"):
        if candidate.is_file():
            return candidate
    return None


def _random_locations(count, seed):
    rng = random.Random(seed)
    chosen = []
    while len(chosen) < count:
        point = (round(rng.uniform(-45.0, 45.0), 4), round(rng.uniform(-180.0, 180.0), 4))
        if all(abs(point[0] - other[0]) + abs(point[1] - other[1]) > 5 for other in chosen):
            chosen.append(point)
    return chosen


def load_experiment_config(path=None):
    source = _config_path(path)
    data = dict(DEFAULTS)
    if source is not None and source.is_file():
        loaded = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"{source}: experiment.yaml must be a mapping")
        data.update(loaded)
        data["_path"] = str(source)
    constellation = data["constellation"]
    if isinstance(constellation, str):
        shells = [item.strip() for item in constellation.split(",") if item.strip()]
    else:
        shells = [str(item) for item in constellation]
    if not shells or any(item not in {"S1", "S2", "S3", "S4", "S5"} for item in shells):
        raise ValueError(f"constellation must contain S1-S5, got {constellation!r}")
    num_uts = int(data["num_uts"])
    pool = ipaddress.ip_network(str(data["ut_pool"]), strict=False)
    if pool.prefixlen > 24:
        raise ValueError("ut_pool must be at least a /24")
    # One /24 per terminal.  ``192.0.2.0/22`` conventionally means four /24s
    # *starting at* 192.0.2.0, so the capacity is the prefix size, not what the
    # normalised network would cover.
    capacity = 1 << max(0, 24 - pool.prefixlen)
    if not 1 <= num_uts <= capacity:
        raise ValueError(
            "num_uts must be between 1 and {} (ut_pool {} provides {} terminal /24s)".format(
                capacity, data["ut_pool"], capacity))
    # ``192.0.2.0/22`` is conventionally written from the first terminal /24,
    # so consecutive /24s are carved from that literal start rather than from
    # the normalised network address (which would be 192.0.0.0/22).
    start = ipaddress.ip_address(str(data["ut_pool"]).split("/")[0])
    if int(start) % 256:
        raise ValueError("ut_pool must start on a /24 boundary")
    subnets = [ipaddress.ip_network("{}/24".format(start + index * 256))
               for index in range(num_uts)]


    locations = data.get("locations")
    if not locations:
        locations = _random_locations(num_uts, int(os.environ.get("SKYSEED_CONFIG_SEED", "20261207")))
    locations = [(float(point[0]), float(point[1])) for point in locations]
    if len(locations) < num_uts:
        locations.extend(_random_locations(num_uts - len(locations),
                                           int(os.environ.get("SKYSEED_CONFIG_SEED", "20261207"))))
    locations = locations[:num_uts]
    data.update({
        "constellation": shells,
        "num_uts": num_uts,
        "locations": locations,
        "period_s": float(data["period_s"]) if data.get("period_s") is not None else None,
        "ut_pool": str(pool),
        "duration": int(data["duration"]),
        "require_distinct_anchors": bool(data.get("require_distinct_anchors", True)),
        "ut_pools": [str(subnet) for subnet in subnets[:num_uts]],
        "destinations": validate_destinations(data.get("destinations") or []),
    })
    data.pop("_path", None)
    return data
