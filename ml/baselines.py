"""Two simple predictors. A fancier model only counts if it beats them.

Both also give a range, because the planner needs one. Their ranges come from how far off they were
on the train engines, grouped by how far off they tend to be at that predicted value.
"""

from typing import Self

import numpy as np
import pandas as pd

from ml.metrics import QUANTILES

# Sensors whose average over 20 flights rises or falls steadily as an engine wears out.
HEALTH_SENSORS = [
    f"sensor_{n:02d}_mean_20" for n in (2, 3, 4, 7, 8, 9, 11, 12, 13, 14, 15, 17, 20, 21)
]


class _WithRange:
    """Adds P10, P50 and P90 around a point estimate, from its errors on the train engines."""

    GROUPS = 10

    def _learn_range(self, point: np.ndarray, rul: np.ndarray) -> None:
        self._edges = np.unique(np.quantile(point, np.linspace(0, 1, self.GROUPS + 1)[1:-1]))
        group = np.searchsorted(self._edges, point)
        self._offsets = np.array(
            [np.quantile((rul - point)[group == g], QUANTILES) for g in range(len(self._edges) + 1)]
        )

    def _with_range(self, point: np.ndarray) -> pd.DataFrame:
        offsets = self._offsets[np.searchsorted(self._edges, point)]
        table = np.maximum(point[:, None] + offsets, 0)
        return pd.DataFrame(
            {"point": point, "p10": table[:, 0], "p50": table[:, 1], "p90": table[:, 2]}
        )


class AverageLife(_WithRange):
    """What you would do without sensors: average life of this engine model, minus flights done."""

    name = "average life"

    def fit(self, table: pd.DataFrame) -> Self:
        life = (
            (table["cycle"] + table["rul"])
            .groupby([table["engine_model"], table["engine_lifecycle_id"]])
            .first()
        )
        self.average = life.groupby("engine_model").mean()
        self._learn_range(self._point(table), table["rul"].to_numpy(dtype=float))
        return self

    def _point(self, table: pd.DataFrame) -> np.ndarray:
        left = table["engine_model"].map(self.average) - table["cycle"]
        return np.maximum(left.to_numpy(dtype=float), 0)

    def predict(self, table: pd.DataFrame) -> pd.DataFrame:
        return self._with_range(self._point(table))


class HealthIndexLine(_WithRange):
    """One number for wear, and a straight line from that number to remaining life.

    The health index is the weighted sum of sensor averages that best follows remaining life on the
    train engines, fitted per engine model. No trees, no interactions, no settings to tune.
    """

    name = "health index line"

    def fit(self, table: pd.DataFrame) -> Self:
        self.weights = {}
        for model, part in table.groupby("engine_model"):
            x = self._inputs(part)
            # Every engine counts the same, however long it lived.
            size = part.groupby("engine_lifecycle_id")["cycle"].transform("size").to_numpy()
            root = np.sqrt(1 / size)[:, None]
            y = part["rul"].to_numpy(dtype=float)[:, None]
            self.weights[model] = np.linalg.lstsq(x * root, y * root, rcond=None)[0][:, 0]
        self._learn_range(self._point(table), table["rul"].to_numpy(dtype=float))
        return self

    @staticmethod
    def _inputs(table: pd.DataFrame) -> np.ndarray:
        # An empty value means a sensor couldn't be trusted. Zero means "like a healthy engine".
        sensors = table[HEALTH_SENSORS].fillna(0.0).to_numpy()
        return np.column_stack([np.ones(len(table)), sensors])

    def _point(self, table: pd.DataFrame) -> np.ndarray:
        point = np.zeros(len(table))
        for model, weights in self.weights.items():
            mine = (table["engine_model"] == model).to_numpy()
            # The same as "@", which prints false overflow warnings on some Macs.
            point[mine] = np.einsum("ij,j->i", self._inputs(table[mine]), weights)
        return np.maximum(point, 0)

    def predict(self, table: pd.DataFrame) -> pd.DataFrame:
        return self._with_range(self._point(table))
