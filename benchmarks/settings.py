"""What both versions of the benchmark need from config/. The same values as in production."""

import yaml

from pipelines.features import CONFIG, healthy_levels
from quality.limits import load_limits


def models() -> dict[str, str]:
    """NASA subset -> engine model."""
    raw = yaml.safe_load((CONFIG / "simulation.yaml").read_text())["engine_models"]
    return {details["subset"]: model for model, details in raw.items()}


def load_settings() -> tuple[str, set[tuple[str, str]], int, list[tuple]]:
    """First day, sensors that never repeat for long, the stuck limit, and healthy levels."""
    limits = load_limits()
    return (
        "2026-01-01",
        set(limits.lively_sensors),
        limits.stuck_after_flights,
        healthy_levels(models()),
    )
