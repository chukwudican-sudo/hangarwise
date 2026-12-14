"""From "how the fleet stands this morning" to one planning problem per base.

The backtest and the daily job on Databricks both use this code. So the plans that are shown are
made in the same way as the plans that were tested.
"""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from optimizer.costs import Costs
from optimizer.problem import Problem
from optimizer.risk import expected_costs
from simulator.config import SimulationConfig
from simulator.fleet import FLYING, WAITING, FleetView

# An aircraft's flights per day are learned as it flies. Until then it counts as an average one.
USUAL_FLIGHTS_PER_DAY = 2.0
DAYS_OF_TRUST = 10


@dataclass(frozen=True)
class Durations:
    swap_days: int
    repair_days: int
    shop_days: int

    @classmethod
    def of(cls, config: SimulationConfig, **changes: int) -> "Durations":
        return cls(
            swap_days=changes.get("swap_days", config.planned_swap_days),
            repair_days=changes.get("repair_days", config.failure_repair_days),
            shop_days=changes.get("shop_days", config.shop_days),
        )


@dataclass(frozen=True)
class PlannerSettings:
    horizon: int = 30
    # Tuned on validation fleets, see optimizer/tune.py
    risk_weight: float = 1.0
    waste_weight: float = 1.0
    # Work allowed per plan, in the solver's own units. About as many seconds on an idle computer.
    effort: float = 2.0


def flight_rate(flights: np.ndarray, days: np.ndarray) -> np.ndarray:
    """Flights per day, from what each aircraft has flown so far on days it could fly."""
    return (flights + USUAL_FLIGHTS_PER_DAY * DAYS_OF_TRUST) / (days + DAYS_OF_TRUST)


def may_be_grounded(aircraft: int, costs: Costs) -> int:
    """How many of a base's aircraft may be on the ground at once. The small number is for rounding
    errors, so that 70% of 30 is 21 and not 22."""
    return aircraft - math.ceil(costs.min_available_share * aircraft - 1e-9)


def room_today(view: FleetView, costs: Costs) -> pd.Series:
    """How many planned swaps each base can start today, after the repairs that are waiting.

    The two simple policies use this. They face the same limits as the optimizer.
    """
    room = view.bases.set_index("base")[["free_crews", "free_slots", "spares"]].min(axis=1)
    waiting = view.aircraft[view.aircraft["status"] == WAITING].groupby("base").size()
    room = room.sub(waiting, fill_value=0)
    here = view.aircraft.groupby("base").size()
    grounded = (view.aircraft["status"] != FLYING).groupby(view.aircraft["base"]).sum()
    allowed = here.map(lambda count: may_be_grounded(count, costs)) - grounded
    return pd.concat([room, allowed], axis=1).min(axis=1).clip(lower=0).astype(int)


def capacity(
    view: FleetView, base: str, horizon: int, durations: Durations, costs: Costs
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """What is left for planned swaps on each coming day: jobs, spares, aircraft to ground.

    Work in progress keeps its crew, slot and spare. Failed aircraft that wait for a repair always
    go first, so they get the first crew and spare that come free, before anything is planned.
    """
    days = np.arange(horizon + durations.swap_days - 1)
    here = view.aircraft[view.aircraft["base"] == base]
    state = view.bases.set_index("base").loc[base]
    ends = view.jobs.loc[view.jobs["base"] == base, "end_day"].to_numpy(dtype=int) - view.day
    back = view.in_shop.loc[view.in_shop["base"] == base, "back_on_day"].to_numpy(dtype=int)
    total = min(state["free_crews"], state["free_slots"]) + len(ends)

    jobs = np.array([(ends > day).sum() for day in days])
    grounded = jobs.copy()
    spares = np.array([state["spares"] + (back - view.day <= day).sum() for day in days])
    for _ in range(int((here["status"] == WAITING).sum())):
        possible = np.flatnonzero((jobs < total) & (spares > 0))
        start = possible[0] if len(possible) else len(days)
        jobs[start : start + durations.repair_days] += 1
        grounded[: start + durations.repair_days] += 1
        spares[start:] -= 1
        spares[start + durations.shop_days :] += 1
    # In a what-if scenario with fewer crews, work in progress may take more than there would be. It
    # goes on, and until it is done nothing else starts. In the normal setting this never happens.
    free, spares = np.maximum(total - jobs, 0), np.maximum(spares[:horizon], 0)
    return free, spares, may_be_grounded(len(here), costs) - grounded


def base_problem(
    view: FleetView,
    base: str,
    predictions: pd.DataFrame,
    flights_per_day: pd.Series,
    durations: Durations,
    costs: Costs,
    settings: PlannerSettings,
) -> Problem:
    """One base's problem this morning.

    predictions: p10, p50 and p90 by aircraft_id. An aircraft without one can't be planned, which is
    right: it has a brand-new engine that hasn't flown yet.
    """
    here = view.aircraft[(view.aircraft["base"] == base) & (view.aircraft["status"] == FLYING)]
    names = [name for name in here["aircraft_id"] if name in predictions.index]
    ranges = predictions.loc[names]
    start_cost, skip_cost = expected_costs(
        ranges["p10"].to_numpy(),
        ranges["p50"].to_numpy(),
        ranges["p90"].to_numpy(),
        flights_per_day.loc[names].to_numpy(),
        settings.horizon,
        durations.swap_days,
        durations.repair_days,
        costs,
        settings.risk_weight,
        settings.waste_weight,
    )
    free_jobs, spares, may_ground = capacity(view, base, settings.horizon, durations, costs)
    return Problem(
        horizon=settings.horizon,
        swap_days=durations.swap_days,
        shop_days=durations.shop_days,
        aircraft=tuple(names),
        start_cost=start_cost,
        skip_cost=skip_cost,
        free_jobs=free_jobs,
        spares=spares,
        may_ground=may_ground,
    )
