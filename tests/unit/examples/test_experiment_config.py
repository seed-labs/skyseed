"""The experiment YAML is the single source for UT count, sites and pools."""
from pathlib import Path

from examples.s4_handover.experiment.ut.experiment_config import load_experiment_config


def test_yaml_carves_one_pool_per_ut(tmp_path):
    path = Path(tmp_path) / "experiment.yaml"
    path.write_text(
        "constellation: [S1, S5]\n"
        "num_uts: 3\n"
        "locations: [[10, 20], [30, 40], [50, 60]]\n"
        "period_s: 1200\n"
        "ut_pool: 192.0.2.0/22\n"
        "duration: 600\n",
        encoding="utf-8",
    )
    config = load_experiment_config(path)
    assert config["constellation"] == ["S1", "S5"]
    assert config["num_uts"] == 3
    assert config["period_s"] == 1200.0
    assert config["locations"] == [(10.0, 20.0), (30.0, 40.0), (50.0, 60.0)]
    assert config["ut_pools"] == ["192.0.2.0/24", "192.0.3.0/24", "192.0.4.0/24"]
