"""From a predicted range to a chance of failure per day, and from there to expected costs.

The model says: one in ten engines lasts shorter than P10, half of them shorter than P50, nine in
ten shorter than P90. Straight lines between those points give the chance that an engine has failed
after any number of flights. It reaches one as far beyond P90 as P50 is before it.

Before P10 a straight line would be wrong: hardly any engine fails in the first half of that time.
The curve there was measured on validation engines, see optimizer/early_failures.py.
"""

from functools import cache
from pathlib import Path

import numpy as np
import pandas as pd

from optimizer.costs import Costs

EARLY_FAILURES = Path(__file__).resolve().parents[1] / "config" / "early_failures.csv"
# Engines with a middle estimate up to this many flights have their own curve before P10.
CLOSE_TO_FAILURE = 20
# Small steps keep the curve valid when a prediction is zero.
TINY = 1e-6


@cache
def _early() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    table = pd.read_csv(EARLY_FAILURES)
    return tuple(table[name].to_numpy() for name in ("share_of_p10", "close_to_failure", "others"))


def curve(p10: float, p50: float, p90: float) -> tuple[np.ndarray, np.ndarray]:
    """The corners of one engine's curve: numbers of flights, and the chance of failure by then."""
    shares, close, others = _early()
    flights = np.concatenate([shares * p10, [p50, p90, 2 * p90 - p50]])
    flights = np.maximum.accumulate(flights) + TINY * np.arange(len(flights))
    chances = np.concatenate([close if p50 <= CLOSE_TO_FAILURE else others, [0.5, 0.9, 1.0]])
    return flights, chances


def chance_of_failure(
    flights: np.ndarray, p10: np.ndarray, p50: np.ndarray, p90: np.ndarray
) -> np.ndarray:
    """Chance that each engine has failed within this many flights: a table, engine by flights.

    flights is one list for all engines, or a table with a row per engine.
    """
    flights = np.broadcast_to(flights, (len(p10), np.shape(flights)[-1]))
    rows = zip(flights, p10, p50, p90, strict=True)
    return np.array([np.interp(row, *curve(*ranges)) for row, *ranges in rows]).reshape(
        flights.shape
    )


def flights_left(flights: np.ndarray, p10: float, p50: float, p90: float) -> np.ndarray:
    """Expected flights still in one engine after flying this many. A failed engine counts as zero.

    That is the area under the curve of still being alive, from that moment on.
    """
    corners, chances = curve(p10, p50, p90)
    alive = 1 - chances
    area = np.concatenate([[0], np.cumsum((alive[1:] + alive[:-1]) / 2 * np.diff(corners))])
    flights = np.clip(flights, corners[0], corners[-1])
    before = np.clip(np.searchsorted(corners, flights, side="right") - 1, 0, len(corners) - 1)
    now = np.interp(flights, corners, alive)
    return area[-1] - area[before] - (flights - corners[before]) * (alive[before] + now) / 2


def expected_costs(
    p10: np.ndarray,
    p50: np.ndarray,
    p90: np.ndarray,
    flights_per_day: np.ndarray,
    horizon: int,
    swap_days: int,
    repair_days: int,
    costs: Costs,
    risk_weight: float = 1.0,
    waste_weight: float = 1.0,
    tail_days: int = 10,
) -> tuple[np.ndarray, np.ndarray]:
    """What it is expected to cost to start each swap on each day, and to plan no swap at all.

    Returns a table (engine by start day) and a list (engine). Three things pull against each other:
      - swap early: certain cost of a planned swap, and life thrown away
      - swap late: a growing chance of a failure, which costs several times as much
      - don't plan it: the same chance of failure over the whole horizon, plus the days right after.
        Without that tail, a plan that moves on every day could push a swap away forever.

    Every engine has to be swapped one day, so an engine without a planned swap is charged a planned
    swap too. Otherwise doing nothing would always look cheaper than it is.

    risk_weight and waste_weight are tuned on validation fleets.
    """
    flown = flights_per_day[:, None] * np.arange(horizon)[None, :]
    failed = chance_of_failure(flown, p10, p50, p90)
    planned = costs.planned_swap + costs.downtime_per_day * swap_days
    failure = risk_weight * (costs.failure_repair + costs.downtime_per_day * repair_days)
    rows = zip(flown, p10, p50, p90, strict=True)
    left = np.array([flights_left(*row) for row in rows]).reshape(flown.shape)
    start = failed * failure + (1 - failed) * planned + waste_weight * costs.wasted_flight * left
    ends = flights_per_day[:, None] * np.array([[horizon, horizon + tail_days]])
    within, tail = chance_of_failure(ends, p10, p50, p90).T
    skip = within * failure + (1 - within) * planned + (tail - within) * failure
    return start, skip
