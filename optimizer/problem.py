"""One base's planning problem on one evening, and the answer to it."""

from dataclasses import dataclass, field
from enum import StrEnum

import numpy as np


@dataclass(frozen=True)
class Problem:
    """Everything the planner may use. Day 0 is tomorrow. It holds no failure points."""

    horizon: int
    swap_days: int
    shop_days: int
    # Aircraft that can be planned: installed engine, flying, with a prediction
    aircraft: tuple[str, ...]
    # Expected cost of starting each swap on each day, and of planning none. See optimizer/risk.py
    start_cost: np.ndarray
    skip_cost: np.ndarray
    # Jobs there is room for on each day, after work in progress and waiting repairs. It reaches
    # swap_days - 1 days past the horizon, because the last swaps are still running then
    free_jobs: np.ndarray
    # Spares that will have come back by each day, minus those promised to waiting repairs
    spares: np.ndarray
    # Aircraft that may be taken out of service on each day without breaking the availability limit
    may_ground: np.ndarray


class Status(StrEnum):
    OPTIMAL = "optimal"
    FEASIBLE = "feasible"
    KEPT_YESTERDAY = "kept_yesterday"
    MOST_URGENT_FIRST = "most_urgent_first"
    INFEASIBLE = "infeasible"


@dataclass(frozen=True)
class Plan:
    status: Status
    # aircraft -> start day
    starts: dict[str, int] = field(default_factory=dict)
    gap: float | None = None
    seconds: float = 0.0
    shortfall: str = ""

    @property
    def is_fallback(self) -> bool:
        return self.status in (Status.KEPT_YESTERDAY, Status.MOST_URGENT_FIRST)


def cost_of(problem: Problem, starts: dict[str, int]) -> float:
    """Expected cost of a set of swaps, including the engines that are left alone."""
    total = 0.0
    for number, name in enumerate(problem.aircraft):
        day = starts.get(name)
        total += problem.skip_cost[number] if day is None else problem.start_cost[number, day]
    return float(total)
