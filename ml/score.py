"""Predict the remaining life of every flying engine, from one day's frozen snapshot."""

import numpy as np
import pandas as pd

from ml.model import RulModel

# In days, from the cautious estimate. The planner looks 30 days ahead.
ACT_NOW, WATCH = 7, 30

COLUMNS = [
    "date_key",
    "engine_lifecycle_id",
    "engine_key",
    "base_key",
    "model_version",
    "last_cycle",
    "rul_p10",
    "rul_p50",
    "rul_p90",
    "rul_point",
    "days_p10",
    "days_p50",
    "health_band",
    "reason_1",
    "reason_2",
    "reason_3",
]


def health_band(days: pd.Series) -> np.ndarray:
    return np.select([days <= ACT_NOW, days <= WATCH], ["act now", "watch"], default="healthy")


def score(model: RulModel, version: int, snapshot: pd.DataFrame) -> pd.DataFrame:
    """One row per flying engine. snapshot: decision_snapshot for one or more days, with engine_key.

    An engine that hasn't flown yet has no sensor values. It is predicted from its age alone, which
    is zero flights, and gets the long and wide range that a new engine deserves.
    """
    flying = snapshot[snapshot["status"] == "flying"].reset_index(drop=True)
    table = flying.rename(columns={"last_cycle": "cycle"})
    predicted, reasons = model.predict(table), model.reasons(table)
    # A new aircraft has no flying history of its own yet. Use the fleet's average until it does.
    rate = flying["flights_per_day"].fillna(flying["flights_per_day"].mean())
    result = pd.DataFrame(
        {
            "date_key": pd.to_datetime(flying["snapshot_date"]).dt.strftime("%Y%m%d").astype(int),
            "engine_lifecycle_id": flying["engine_lifecycle_id"],
            "engine_key": flying["engine_key"],
            "base_key": flying["base"],
            "model_version": version,
            "last_cycle": flying["last_cycle"],
            "rul_p10": predicted["p10"].round(2),
            "rul_p50": predicted["p50"].round(2),
            "rul_p90": predicted["p90"].round(2),
            "rul_point": predicted["point"].round(2),
            "days_p10": (predicted["p10"] / rate).round(2),
            "days_p50": (predicted["p50"] / rate).round(2),
        }
    )
    result["health_band"] = health_band(result["days_p10"])
    return pd.concat([result, reasons], axis=1)[COLUMNS]
