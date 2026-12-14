"""Small made-up engines with all feature columns, so the model tests need no data and no Spark."""

import numpy as np
import pandas as pd

from ml.model import ENGINE_MODELS
from pipelines.features import FEATURES


def engines(count: int = 60, seed: int = 4, prefix: str = "HIST") -> pd.DataFrame:
    """Sensor 11 rises and sensor 12 falls as an engine wears out. The other sensors are noise."""
    rng = np.random.default_rng(seed)
    parts = []
    for number in range(count):
        life = int(rng.integers(60, 180))
        cycle = np.arange(1, life + 1)
        wear = 8 * np.exp(-(life - cycle) / 25)
        table = pd.DataFrame(rng.normal(0, 1, (life, len(FEATURES))), columns=FEATURES)
        for name in FEATURES:
            if name.startswith("sensor_11") and "sd" not in name:
                table[name] = wear * (0.1 if "slope" in name else 1) + rng.normal(0, 0.3, life)
            if name.startswith("sensor_12") and "sd" not in name:
                table[name] = -wear * (0.1 if "slope" in name else 1) + rng.normal(0, 0.3, life)
        table["cycle"], table["rul"] = cycle, life - cycle
        table["engine_lifecycle_id"] = f"{prefix}-{number:03d}"
        table["source_engine"] = table["engine_lifecycle_id"]
        table["engine_model"] = ENGINE_MODELS[number % 4]
        parts.append(table)
    return pd.concat(parts, ignore_index=True)
