"""How good is a prediction of remaining life? Every number in the model reports comes from here.

All of them compare with the true remaining life without any cap.
"""

import numpy as np
import pandas as pd

QUANTILES = (0.1, 0.5, 0.9)

# Flights left, from urgent to far away. Being 20 flights off matters a lot in the first group and
# hardly at all in the last, so one average over everything would hide what counts.
BUCKETS = [(0, 25), (26, 50), (51, 100), (101, 150), (151, 10_000)]


def bucket_name(low: int, high: int) -> str:
    return f"{low}-{high}" if high < 10_000 else f"over {low - 1}"


def rmse(true: np.ndarray, predicted: np.ndarray) -> float:
    return float(np.sqrt(np.mean((np.asarray(predicted) - np.asarray(true)) ** 2)))


def nasa_score(true: np.ndarray, predicted: np.ndarray) -> float:
    """NASA's penalty, summed over engines. Lower is better.

    Predicting too much life is punished harder than predicting too little: an engine that fails
    before you expected it is worse than one that is taken off early.
    """
    late = np.asarray(predicted, dtype=float) - np.asarray(true, dtype=float)
    return float(np.sum(np.where(late < 0, np.exp(-late / 13), np.exp(late / 10)) - 1))


def pinball(true: np.ndarray, predicted: np.ndarray, quantile: float) -> float:
    """The loss that a quantile prediction should make as small as possible."""
    gap = np.asarray(true, dtype=float) - np.asarray(predicted, dtype=float)
    return float(np.mean(np.maximum(quantile * gap, (quantile - 1) * gap)))


def share_below(true: np.ndarray, predicted: np.ndarray) -> float:
    """Share of engines that lasted shorter than predicted. Should be 10% for P10."""
    return float(np.mean(np.asarray(true) < np.asarray(predicted)))


def coverage(true: np.ndarray, low: np.ndarray, high: np.ndarray) -> float:
    """Share of engines whose true life is inside the range. Should be 80% for P10 to P90."""
    true = np.asarray(true)
    return float(np.mean((true >= np.asarray(low)) & (true <= np.asarray(high))))


def report(table: pd.DataFrame) -> dict[str, float]:
    """All metrics for one group of predictions. Needs rul, point, p10, p50 and p90."""
    true = table["rul"].to_numpy()
    result = {"rows": len(table), "rmse": rmse(true, table["point"])}
    for quantile, name in zip(QUANTILES, ("p10", "p50", "p90"), strict=True):
        result[f"pinball_{name}"] = pinball(true, table[name], quantile)
    result["share_below_p10"] = share_below(true, table["p10"])
    result["coverage"] = coverage(true, table["p10"], table["p90"])
    result["width"] = float(np.mean(table["p90"] - table["p10"]))
    return result


def report_by(table: pd.DataFrame) -> pd.DataFrame:
    """The same metrics for everything, per engine model, and per group of life left."""
    groups = {("all", "all"): table}
    for model, part in table.groupby("engine_model"):
        groups["engine_model", model] = part
    for low, high in BUCKETS:
        part = table[table["rul"].between(low, high)]
        if len(part):
            groups["life_left", bucket_name(low, high)] = part
    rows = [{"split": a, "group": b} | report(part) for (a, b), part in groups.items()]
    return pd.DataFrame(rows)
