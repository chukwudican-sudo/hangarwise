"""The three maintenance policies that are compared.

  FixedInterval  swap every engine after N flights. What many operators do without sensor data.
  Threshold      swap when the predicted remaining life drops below T. The simple use of a model.
  Optimizer      plan 30 days ahead with the whole predicted range, the costs and the limits.

All three get the same FleetView every morning and face the same limits. None of them ever sees the
World, which holds the failure points. The last two get predictions from a Forecaster.
"""

from typing import Protocol

import numpy as np
import pandas as pd

from optimizer.costs import Costs
from optimizer.plan import make_plan
from optimizer.problem import Plan
from optimizer.situation import (
    Durations,
    PlannerSettings,
    base_problem,
    flight_rate,
    room_today,
)
from simulator.fleet import FLYING, FleetView


class Forecaster(Protocol):
    def __call__(self, view: FleetView) -> pd.DataFrame:
        """point, p10, p50 and p90 by aircraft_id, for every aircraft whose engine has flown."""


def _most_urgent(due: pd.DataFrame, room: pd.Series) -> list[str]:
    """due: aircraft_id, base and urgency. As many as each base has room for, most urgent first."""
    due = due.sort_values(["urgency", "aircraft_id"], ascending=[False, True])
    rank = due.groupby("base").cumcount()
    return due.loc[rank < due["base"].map(room), "aircraft_id"].tolist()


class FixedInterval:
    def __init__(self, flights: int, costs: Costs):
        self.flights, self.costs = flights, costs

    def __call__(self, view: FleetView) -> list[str]:
        table = view.aircraft[view.aircraft["status"] == FLYING]
        due = table[table["cycles"] >= self.flights]
        return _most_urgent(due.assign(urgency=due["cycles"]), room_today(view, self.costs))


class Threshold:
    def __init__(self, forecaster: Forecaster, estimate: str, flights: float, costs: Costs):
        """estimate: which prediction to compare with the limit, for example "p10"."""
        self.forecaster, self.estimate, self.flights = forecaster, estimate, flights
        self.costs = costs

    def __call__(self, view: FleetView) -> list[str]:
        predicted = self.forecaster(view)[self.estimate]
        table = view.aircraft[view.aircraft["status"] == FLYING]
        left = table["aircraft_id"].map(predicted)
        due = table.assign(urgency=-left)[left < self.flights]
        return _most_urgent(due, room_today(view, self.costs))


class FlightCounter:
    """Learns how often each aircraft flies, only from what can be seen every morning."""

    def __init__(self) -> None:
        self._last: pd.DataFrame | None = None
        self._flights = pd.Series(dtype=float)
        self._days = pd.Series(dtype=float)

    def __call__(self, view: FleetView) -> pd.Series:
        now = view.aircraft.set_index("aircraft_id")[["engine_lifecycle_id", "cycles", "status"]]
        if self._last is None:
            self._flights = pd.Series(0.0, index=now.index)
            self._days = pd.Series(0.0, index=now.index)
        else:
            before = self._last.loc[now.index]
            # The engine is the same and it could fly: the counter moved by yesterday's flights.
            flew = (before["status"] == FLYING) & (
                before["engine_lifecycle_id"] == now["engine_lifecycle_id"]
            )
            # An engine that failed yesterday didn't make a full day of flights.
            flew &= now["status"] == FLYING
            self._flights += (now["cycles"] - before["cycles"]).where(flew, 0)
            self._days += flew
        self._last = now
        rate = flight_rate(self._flights.to_numpy(), self._days.to_numpy())
        return pd.Series(rate, index=now.index)


class Optimizer:
    """Makes a new plan for every base every morning, and starts the swaps planned for today."""

    def __init__(
        self,
        forecaster: Forecaster,
        durations: Durations,
        costs: Costs,
        settings: PlannerSettings,
    ):
        self.forecaster, self.durations = forecaster, durations
        self.costs, self.settings = costs, settings
        self.flights_per_day = FlightCounter()
        # One row per base and day: status, gap, seconds, swaps
        self.log: list[dict] = []
        self._plans: dict[str, dict[str, int]] = {}

    def __call__(self, view: FleetView) -> list[str]:
        predictions, rates = self.forecaster(view), self.flights_per_day(view)
        today: list[tuple[float, str]] = []
        for base in view.bases["base"]:
            problem = base_problem(
                view, base, predictions, rates, self.durations, self.costs, self.settings
            )
            # Yesterday's plan, seen from today: every swap is one day closer.
            yesterday = {name: day - 1 for name, day in self._plans.get(base, {}).items()}
            plan = make_plan(problem, yesterday, self.settings.effort)
            self._plans[base] = plan.starts
            self._write_down(view.day, base, plan)
            number = {name: i for i, name in enumerate(problem.aircraft)}
            for name, day in plan.starts.items():
                if day == 0:
                    i = number[name]
                    today.append((problem.skip_cost[i] - problem.start_cost[i, 0], name))
        return [name for _, name in sorted(today, key=lambda item: (-item[0], item[1]))]

    def _write_down(self, day: int, base: str, plan: Plan) -> None:
        self.log.append(
            {
                "day": day,
                "base": base,
                "status": str(plan.status),
                "gap": np.nan if plan.gap is None else plan.gap,
                "seconds": plan.seconds,
                "swaps": len(plan.starts),
                "shortfall": plan.shortfall,
            }
        )
