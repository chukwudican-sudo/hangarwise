"""Load everything the checks compare the data with. All of it comes from config/."""

import csv
from dataclasses import dataclass
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parents[1] / "config"


@dataclass(frozen=True)
class Limits:
    stuck_after_flights: int
    max_deviation: float
    drift_min_share: float
    volume_days_before: int
    volume_min_share: float
    # (engine_model, sensor) pairs that never repeat a value for long while healthy
    lively_sensors: tuple[tuple[str, str], ...]
    # (engine_model, flying condition, temperature sensor, healthy average)
    healthy_temperatures: tuple[tuple[str, int, str, float], ...]


def _rows(name: str) -> list[dict[str, str]]:
    with (CONFIG / name).open() as file:
        return list(csv.DictReader(file))


def load_limits() -> Limits:
    raw = yaml.safe_load((CONFIG / "quality.yaml").read_text())
    models = yaml.safe_load((CONFIG / "simulation.yaml").read_text())["engine_models"]
    sensors = yaml.safe_load((CONFIG / "sensors.yaml").read_text())
    model_of = {details["subset"]: model for model, details in models.items()}
    hot = {name for name, details in sensors.items() if details["unit"] == "rankine"}
    return Limits(
        stuck_after_flights=raw["stuck_after_flights"],
        max_deviation=raw["unit_drift"]["max_deviation"],
        drift_min_share=raw["unit_drift"]["min_share"],
        volume_days_before=raw["volume"]["days_before"],
        volume_min_share=raw["volume"]["min_share"],
        lively_sensors=tuple(
            (model_of[row["subset"]], row["sensor"])
            for row in _rows("sensor_runs.csv")
            if int(row["longest_run"]) < raw["stuck_after_flights"]
        ),
        healthy_temperatures=tuple(
            (model_of[row["subset"]], int(row["regime"]), row["sensor"], float(row["mean"]))
            for row in _rows("sensor_stats.csv")
            if row["sensor"] in hot
        ),
    )
