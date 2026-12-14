"""The remaining-life model: a best estimate, and a calibrated range around it.

Three parts, fitted in this order:
  1. a point model, on train engines
  2. one quantile model for P10, P50 and P90, on train engines
  3. small corrections per group of predictions, on validation engines (calibration)

Why calibrate: the planner takes P10 at its word. "One in ten engines lasts shorter than this" has
to be true for engines the model has never seen, also close to failure.
"""

from dataclasses import dataclass, field
from typing import Self

import numpy as np
import pandas as pd
import xgboost as xgb

from ml.metrics import QUANTILES
from pipelines.features import FEATURES

ENGINE_MODELS = ("SIM-100", "SIM-200", "SIM-300", "SIM-400")
INPUTS = ["cycle", *FEATURES, *(f"is_{name}" for name in ENGINE_MODELS)]
SEED = 20261214

# Chosen by cross-validation on train engines. See docs/model-selection.md.
SETTINGS = {
    "n_estimators": 300,
    "max_depth": 4,
    "learning_rate": 0.05,
    "min_child_weight": 1.0,
    "subsample": 0.8,
    "colsample_bytree": 0.5,
    "reg_lambda": 5.0,
}


def inputs(table: pd.DataFrame) -> pd.DataFrame:
    """The columns the model sees, in a fixed order. XGBoost can handle empty values."""
    unknown = set(table["engine_model"]) - set(ENGINE_MODELS)
    if unknown:
        raise ValueError(f"The model has never seen engine model {sorted(unknown)}")
    x = table[["cycle", *FEATURES]].astype("float32")
    for name in ENGINE_MODELS:
        x[f"is_{name}"] = (table["engine_model"] == name).astype("float32")
    return x[INPUTS]


def engine_weights(table: pd.DataFrame) -> np.ndarray:
    """Every engine counts the same, however many flights it made. The average weight is 1."""
    size = table.groupby("engine_lifecycle_id")["cycle"].transform("size")
    weight = 1 / size.to_numpy(dtype=float)
    return weight / weight.mean()


@dataclass
class Calibration:
    """Corrections in flights, per group of similar predictions.

    Groups are made by the raw P50, so engines close to failure get their own correction. P10 and
    P90 are corrected separately: a range can cover 80% while its lower end is still wrong.
    """

    edges: np.ndarray = field(default_factory=lambda: np.array([20.0, 40.0, 70.0, 110.0, 160.0]))
    shift: np.ndarray | None = None

    def fit(self, raw: np.ndarray, rul: np.ndarray, weight: np.ndarray) -> Self:
        group = np.searchsorted(self.edges, raw[:, 1])
        self.shift = np.zeros((len(self.edges) + 1, 3))
        for g in range(len(self.edges) + 1):
            mine = group == g
            if mine.sum() < 200:
                continue
            for column, quantile in ((0, QUANTILES[0]), (2, QUANTILES[2])):
                gap = rul[mine] - raw[mine, column]
                self.shift[g, column] = _weighted_quantile(gap, quantile, weight[mine])
        return self

    def apply(self, raw: np.ndarray) -> np.ndarray:
        if self.shift is None:
            return raw
        return raw + self.shift[np.searchsorted(self.edges, raw[:, 1])]


def _weighted_quantile(values: np.ndarray, quantile: float, weight: np.ndarray) -> float:
    order = np.argsort(values)
    share = np.cumsum(weight[order]) / weight.sum()
    return float(values[order][min(np.searchsorted(share, quantile), len(values) - 1)])


@dataclass
class RulModel:
    settings: dict = field(default_factory=lambda: dict(SETTINGS))
    # Life is capped at this many flights for the benchmark model only. Never for the planner.
    cap: int | None = None
    seed: int = SEED
    point: xgb.XGBRegressor | None = None
    quantile: xgb.XGBRegressor | None = None
    calibration: Calibration = field(default_factory=Calibration)

    def fit(self, train: pd.DataFrame) -> Self:
        x, weight = inputs(train), engine_weights(train)
        y = train["rul"].to_numpy(dtype=float)
        if self.cap is not None:
            y = np.minimum(y, self.cap)
        common = self.settings | {"random_state": self.seed, "tree_method": "hist", "n_jobs": 4}
        self.point = xgb.XGBRegressor(objective="reg:squarederror", **common)
        self.point.fit(x, y, sample_weight=weight)
        self.quantile = xgb.XGBRegressor(
            objective="reg:quantileerror", quantile_alpha=np.array(QUANTILES), **common
        )
        self.quantile.fit(x, y, sample_weight=weight)
        return self

    def calibrate(self, validation: pd.DataFrame) -> Self:
        self.calibration = Calibration().fit(
            self.quantile.predict(inputs(validation)).astype(float),
            validation["rul"].to_numpy(dtype=float),
            engine_weights(validation),
        )
        return self

    def predict(self, table: pd.DataFrame) -> pd.DataFrame:
        """point, p10, p50 and p90, in order and never negative. fixed: whether that needed help."""
        x = inputs(table)
        raw = self.calibration.apply(self.quantile.predict(x).astype(float))
        # Quantile models can cross. Sorting is the standard repair, and how often it happens is
        # reported, because needing it a lot would be a bad sign.
        ordered = np.maximum(np.sort(raw, axis=1), 0)
        return pd.DataFrame(
            {
                "point": np.maximum(self.point.predict(x).astype(float), 0),
                "p10": ordered[:, 0],
                "p50": ordered[:, 1],
                "p90": ordered[:, 2],
                "fixed": (np.diff(raw, axis=1) < 0).any(axis=1),
            },
            index=table.index,
        )
