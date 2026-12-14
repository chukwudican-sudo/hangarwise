"""How do failures spread out before P10? Measured once, on validation engines.

  python -m optimizer.early_failures      writes config/early_failures.csv

P10 says that one in ten engines fails earlier, but not how much earlier. The planner needs to know:
if those failures were spread evenly from today on, waiting would always look dangerous, and every
engine would be swapped far too soon.

Measured on simulated fleets of validation engines, each predicted with a calibration that has not
seen that engine or a copy of it. Backtest engines are never used here.
"""

import numpy as np
import pandas as pd

from ml.calibration_study import tested
from ml.model import RulModel
from ml.training_data import OUTPUT
from optimizer.risk import CLOSE_TO_FAILURE, EARLY_FAILURES

SHARES = (0.0, 0.25, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
# Below this, a share of P10 is less than one or two flights and means nothing.
SMALLEST_P10 = 5


def measure(predictions: pd.DataFrame) -> pd.DataFrame:
    """Chance of failure before each share of P10, scaled so that it is exactly 10% at P10."""
    table = predictions[predictions["p10"] >= SMALLEST_P10]
    close = table["p50"] <= CLOSE_TO_FAILURE
    result = pd.DataFrame({"share_of_p10": SHARES})
    for name, rows in (("close_to_failure", table[close]), ("others", table[~close])):
        before = np.array([(rows["rul"] < share * rows["p10"]).mean() for share in SHARES])
        result[name] = (0.1 * before / before[-1]).round(5)
    return result


def main() -> None:
    data = pd.read_parquet(OUTPUT)
    part = {name: rows.reset_index(drop=True) for name, rows in data.groupby("partition")}
    fleet = part["calibration"]
    result = measure(tested(RulModel().fit(part["train"]), fleet, fleet))
    result.to_csv(EARLY_FAILURES, index=False, lineterminator="\n")
    print(result.to_string(index=False))


if __name__ == "__main__":
    main()
