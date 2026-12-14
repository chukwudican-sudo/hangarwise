"""Load the assumed costs from config/costs.yaml."""

from dataclasses import dataclass
from pathlib import Path

import yaml

FILE = Path(__file__).resolve().parents[1] / "config" / "costs.yaml"


@dataclass(frozen=True)
class Costs:
    planned_swap: float
    failure_repair: float
    downtime_per_day: float
    wasted_flight: float
    min_available_share: float


def load_costs(path: Path = FILE) -> Costs:
    return Costs(**yaml.safe_load(path.read_text()))
