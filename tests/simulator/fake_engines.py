"""A small made-up dataset in the shape of C-MAPSS, so these tests need no download."""

import numpy as np
import pandas as pd

from simulator.source import SENSORS, SETTINGS, SUBSETS

# Short lives, so engines fail within a short test run.
SHORTEST, LONGEST = 25, 70


def make_engines(units_per_subset: int = 12, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    parts = []
    for subset in SUBSETS:
        for unit in range(1, units_per_subset + 1):
            life = int(rng.integers(SHORTEST, LONGEST + 1))
            cycle = np.arange(1, life + 1)
            table = pd.DataFrame({"subset": subset, "unit": unit, "cycle": cycle})
            conditions = (
                [0.0] if subset in ("FD001", "FD003") else [0.0, 10.0, 20.0, 25.0, 35.0, 42.0]
            )
            altitude = rng.choice(conditions, size=life)
            table[SETTINGS[0]] = (altitude + rng.normal(0, 0.002, life)).round(4)
            table[SETTINGS[1]] = (altitude / 50 + rng.normal(0, 0.0003, life)).round(4)
            table[SETTINGS[2]] = 100.0
            for number, sensor in enumerate(SENSORS, start=1):
                if sensor == "sensor_01":
                    # One sensor that never changes, like several real ones.
                    table[sensor] = 518.67
                else:
                    wear = (cycle / life) ** 2 * number
                    values = 100.0 * number + altitude + wear + rng.normal(0, 0.5, life)
                    table[sensor] = values.round(2)
            parts.append(table)
    return pd.concat(parts, ignore_index=True)


def lives_of(engines: pd.DataFrame) -> pd.DataFrame:
    return engines.groupby(["subset", "unit"])["cycle"].max().rename("life").reset_index()
