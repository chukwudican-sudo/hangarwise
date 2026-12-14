"""The tuned settings of the three policies, from config/policies.yaml."""

from pathlib import Path

import yaml

FILE = Path(__file__).resolve().parents[1] / "config" / "policies.yaml"
TITLES = {
    "fixed_interval": "Fixed interval",
    "threshold": "Threshold rule",
    "optimizer": "Optimizer",
}


def load_settings(path: Path = FILE) -> dict[str, dict]:
    return yaml.safe_load(path.read_text())
