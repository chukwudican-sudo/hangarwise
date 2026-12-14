"""Has the fleet's data moved away from what the model was trained on?

Uses the population stability index: cut each feature into ten groups that are equally large in the
training data, then see how the fleet is spread over the same groups. A common rule of thumb reads
the index as: below 0.1 nothing, up to 0.25 worth a look, above that a real change.

A raw comparison would raise an alarm for a harmless reason: a fleet that swaps its engines early
has fewer worn ones than the training data, where every engine ran until it failed. So the training
data is weighted to the same mix of ages as the fleet first.
"""

import numpy as np
import pandas as pd

from pipelines.features import FEATURES

LOOK, ALARM = 0.1, 0.25
AGE_EDGES = np.array([25, 50, 75, 100, 125, 150, 175, 200, 250])
TINY = 1e-4


def index(expected: np.ndarray, weight: np.ndarray, actual: np.ndarray) -> float:
    """Population stability index of one feature. Empty values are left out."""
    keep = ~np.isnan(expected)
    expected, weight, actual = expected[keep], weight[keep], actual[~np.isnan(actual)]
    if not len(expected) or not len(actual):
        return float("nan")
    order = np.argsort(expected)
    share = np.cumsum(weight[order]) / weight.sum()
    edges = np.unique(
        [expected[order][np.searchsorted(share, q)] for q in np.linspace(0.1, 0.9, 9)]
    )
    groups = len(edges) + 1
    old = np.bincount(np.searchsorted(edges, expected), weights=weight, minlength=groups)
    new = np.bincount(np.searchsorted(edges, actual), minlength=groups)
    old, new = np.maximum(old / old.sum(), TINY), np.maximum(new / new.sum(), TINY)
    return float(np.sum((new - old) * np.log(new / old)))


def same_ages(training: pd.DataFrame, fleet: pd.DataFrame) -> np.ndarray:
    """Weights that give the training data the fleet's mix of engine models and ages."""
    keys = [
        t["engine_model"].astype(str) + "/" + np.searchsorted(AGE_EDGES, t["cycle"]).astype(str)
        for t in (training, fleet)
    ]
    wanted, have = keys[1].value_counts(normalize=True), keys[0].value_counts(normalize=True)
    return keys[0].map(wanted / have).fillna(0.0).to_numpy()


def drift_report(training: pd.DataFrame, fleet: pd.DataFrame) -> pd.DataFrame:
    """One row per feature, the most changed first."""
    weight = same_ages(training, fleet)
    values = [
        index(training[f].to_numpy(dtype=float), weight, fleet[f].to_numpy(dtype=float))
        for f in FEATURES
    ]
    table = pd.DataFrame({"feature": FEATURES, "index": np.round(values, 4)})
    table["verdict"] = np.select(
        [table["index"] > ALARM, table["index"] > LOOK], ["changed", "worth a look"], "stable"
    )
    return table.sort_values("index", ascending=False, ignore_index=True)
