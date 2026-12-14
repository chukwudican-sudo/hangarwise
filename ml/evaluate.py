"""Fair numbers for a model that was calibrated on the validation engines.

Calibrating and testing on the same engines would always look good. So the validation engines are
cut in two halves: calibrate on one, test on the other, then swap. Every engine is tested exactly
once, by a calibration that has never seen it.
"""

import copy

import numpy as np
import pandas as pd

from ml.baselines import AverageLife, HealthIndexLine
from ml.metrics import report_by
from ml.model import RulModel


def halves(table: pd.DataFrame, seed: int = 1) -> pd.Series:
    """Give every engine to one of two halves, spread evenly over the engine models."""
    engines = table[["engine_model", "engine_lifecycle_id"]].drop_duplicates()
    shuffled = engines.sample(frac=1, random_state=seed).sort_values("engine_model", kind="stable")
    half = pd.Series(np.arange(len(shuffled)) % 2, index=shuffled["engine_lifecycle_id"])
    return table["engine_lifecycle_id"].map(half)


def cross_calibrated(model: RulModel, validation: pd.DataFrame) -> pd.DataFrame:
    """Predictions for every validation flight, each calibrated on the other half of the engines."""
    half, parts = halves(validation), []
    for number in (0, 1):
        copied = copy.copy(model)
        copied.calibrate(validation[half != number])
        parts.append(copied.predict(validation[half == number]))
    return pd.concat(parts).loc[validation.index]


def compare(model: RulModel, train: pd.DataFrame, validation: pd.DataFrame) -> pd.DataFrame:
    """The model next to both baselines, on the same validation engines."""
    facts = validation[["engine_model", "rul"]]
    tables = {"model": cross_calibrated(model, validation)}
    for baseline in (AverageLife(), HealthIndexLine()):
        tables[baseline.name] = baseline.fit(train).predict(validation.reset_index(drop=True))
        tables[baseline.name].index = validation.index
    reports = [
        report_by(pd.concat([facts, table], axis=1)).assign(predictor=name)
        for name, table in tables.items()
    ]
    return pd.concat(reports, ignore_index=True)


def headline(comparison: pd.DataFrame) -> dict[str, float]:
    """The few numbers that decide whether a challenger is better than the champion."""
    rows = comparison[comparison["predictor"] == "model"].set_index(["split", "group"])
    overall, close = rows.loc[("all", "all")], rows.loc[("life_left", "0-25")]
    return {
        "val_rmse": overall["rmse"],
        "val_rmse_close": close["rmse"],
        "val_pinball_p10": overall["pinball_p10"],
        "val_pinball_p10_close": close["pinball_p10"],
        "val_share_below_p10": overall["share_below_p10"],
        "val_coverage": overall["coverage"],
        "val_width": overall["width"],
    }
