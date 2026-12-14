"""The tuned settings of the three policies, and the optimizer's weights per what-if scenario."""

from pathlib import Path

import yaml

FILE = Path(__file__).resolve().parents[1] / "config" / "policies.yaml"
# Written by optimizer/scenarios.py
SCENARIO_FILE = FILE.with_name("scenario_weights.yaml")
TITLES = {
    "fixed_interval": "Fixed interval",
    "threshold": "Threshold rule",
    "optimizer": "Optimizer",
}


def load_settings(path: Path = FILE) -> dict[str, dict]:
    return yaml.safe_load(path.read_text())


def weights_for(scenario_key: str) -> dict[str, float]:
    """The optimizer's weights in one scenario. With few crews or a slow shop it has to start
    earlier, and weights that are right for the usual situation would make it wait too long."""
    return yaml.safe_load(SCENARIO_FILE.read_text())[scenario_key]
