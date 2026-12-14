"""Tonight's plan for the real pipeline: from gold tables to a checked plan for every scenario.

The simulator hands its policies a FleetView every morning. Here the same view is put together from
what the pipeline knows on the evening before: the frozen snapshot and the maintenance events. From
there on, the code is the same as in the backtest.
"""

import datetime as dt

import numpy as np
import pandas as pd

from optimizer.costs import Costs
from optimizer.plan import make_plan
from optimizer.problem import Plan, Problem
from optimizer.risk import chance_of_failure
from optimizer.scenario import Scenario
from optimizer.situation import Durations, PlannerSettings, base_problem
from simulator.config import SimulationConfig
from simulator.fleet import FLYING, IN_HANGAR, WAITING, FleetView

PLAN_SCHEMA = (
    "date_key INT, scenario_key STRING, aircraft_id STRING, engine_key STRING, base_key STRING,"
    " start_date DATE, end_date DATE, rul_p10 DOUBLE, rul_p50 DOUBLE, chance_of_failure DOUBLE,"
    " cost DOUBLE"
)
STATUS_SCHEMA = (
    "date_key INT, scenario_key STRING, base_key STRING, status STRING, gap DOUBLE,"
    " seconds DOUBLE, swaps INT, shortfall STRING"
)
CAPACITY_SCHEMA = (
    "date_key INT, scenario_key STRING, base_key STRING, day DATE, room INT, busy INT,"
    " planned INT, spares_left INT"
)


def names(schema: str) -> list[str]:
    return [column.split()[0] for column in schema.split(", ")]


def tomorrow_morning(
    snapshot: pd.DataFrame,
    events: pd.DataFrame,
    config: SimulationConfig,
    date: dt.date,
    scenario: Scenario | None = None,
) -> FleetView:
    """How the fleet will stand on the morning after this date, as far as anyone can know tonight.

    snapshot: decision_snapshot of this date. events: maintenance events up to this evening, with
    event_time, event_type, reason, aircraft_id and base.

    In a what-if scenario, work that has started goes on as it was. Only what comes next changes.
    """
    crews = scenario.crews if scenario else config.crews_per_base
    shop_days = scenario.shop_days if scenario else config.shop_days
    today = (date - config.start_date).days + 1
    took = {"planned": config.planned_swap_days, "failure": config.failure_repair_days}

    started = events[events["event_type"] == "swap_started"]
    start = pd.to_datetime(started["event_time"]).dt.normalize() - pd.Timestamp(config.start_date)
    jobs = started[["aircraft_id", "base", "reason"]].assign(start_day=start.dt.days)
    jobs["end_day"] = jobs["start_day"] + jobs["reason"].map(took)
    jobs["back_on_day"] = jobs["start_day"] + shop_days
    in_shop = jobs[jobs["back_on_day"] > today]
    running = jobs[jobs["end_day"] > today]
    # A job that ends tomorrow morning: the aircraft can fly, with an engine that never has.
    ready = jobs[jobs["end_day"] == today]

    installed = pd.DataFrame(
        {
            "aircraft_id": snapshot["aircraft_id"],
            "base": snapshot["base"],
            "cycles": snapshot["last_cycle"],
            "status": snapshot["status"].map({"flying": FLYING, "failed": WAITING}),
        }
    )
    if installed["status"].isna().any():
        raise ValueError(f"Unknown status in the snapshot: {set(snapshot['status'])}")
    aircraft = pd.concat(
        [
            installed,
            ready[["aircraft_id", "base"]].assign(cycles=0, status=FLYING),
            running[["aircraft_id", "base"]].assign(cycles=0, status=IN_HANGAR),
        ],
        ignore_index=True,
    )
    if aircraft["aircraft_id"].duplicated().any():
        raise ValueError("An aircraft can't be in the hangar and have an engine at the same time")

    codes = [base.code for base in config.bases]
    busy = running.groupby("base").size().reindex(codes, fill_value=0).to_numpy()
    away = in_shop.groupby("base").size().reindex(codes, fill_value=0).to_numpy()
    bases = pd.DataFrame(
        {
            "base": codes,
            "free_crews": crews - busy,
            "free_slots": config.hangar_slots_per_base - busy,
            # Every engine that comes off goes to the shop, so spares are either here or there.
            "spares": config.spares_per_base - away,
        }
    )
    return FleetView(
        day=today,
        date=date + dt.timedelta(days=1),
        aircraft=aircraft.sort_values("aircraft_id", ignore_index=True),
        bases=bases,
        in_shop=in_shop[["base", "back_on_day"]].reset_index(drop=True),
        jobs=running[["aircraft_id", "base", "reason", "start_day", "end_day"]].reset_index(
            drop=True
        ),
    )


def plan_tonight(
    view: FleetView,
    predictions: pd.DataFrame,
    config: SimulationConfig,
    costs: Costs,
    settings: PlannerSettings,
    scenario: Scenario,
    yesterday: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """One scenario's plans for all bases.

    Returns rows for fact_maintenance_plan, fact_plan_status and fact_plan_capacity.

    predictions: p10, p50, p90, flights_per_day and engine_key by aircraft_id, for engines that have
    flown. yesterday: yesterday's rows of fact_maintenance_plan for this scenario.
    """
    durations = Durations.of(config, shop_days=scenario.shop_days)
    date_key = int((view.date - dt.timedelta(days=1)).strftime("%Y%m%d"))
    earlier: dict[str, int] = {}
    if yesterday is not None:
        first = pd.Timestamp(view.date)
        days = (pd.to_datetime(yesterday["start_date"]) - first).dt.days
        earlier = dict(zip(yesterday["aircraft_id"], days, strict=True))
    plans, states, limits = [], [], []
    for base in view.bases["base"]:
        problem = base_problem(
            view, base, predictions, predictions["flights_per_day"], durations, costs, settings
        )
        plan = make_plan(problem, earlier, settings.effort)
        plans += _rows(view, base, problem, plan, predictions)
        states.append((base, plan))
        limits += _limits(
            view, base, problem, plan, min(scenario.crews, config.hangar_slots_per_base)
        )
    key = {"date_key": date_key, "scenario_key": scenario.key}
    status = pd.DataFrame(
        {
            "base_key": [base for base, _ in states],
            "status": [str(plan.status) for _, plan in states],
            "gap": [plan.gap for _, plan in states],
            "seconds": [round(plan.seconds, 4) for _, plan in states],
            "swaps": [len(plan.starts) for _, plan in states],
            "shortfall": [plan.shortfall or None for _, plan in states],
        }
    ).assign(**key)
    table = pd.DataFrame(plans, columns=names(PLAN_SCHEMA)[2:]).assign(**key)
    room = pd.DataFrame(limits, columns=names(CAPACITY_SCHEMA)[2:]).assign(**key)
    return table[names(PLAN_SCHEMA)], status[names(STATUS_SCHEMA)], room[names(CAPACITY_SCHEMA)]


def _limits(view: FleetView, base: str, problem: Problem, plan: Plan, room: int) -> list[tuple]:
    """What the planner had to work with on each coming day, and what it used."""
    starts = np.array(list(plan.starts.values()), dtype=int)
    rows = []
    for day in range(problem.horizon):
        planned = int(((starts <= day) & (day < starts + problem.swap_days)).sum())
        in_shop = int(((starts <= day) & (day < starts + problem.shop_days)).sum())
        busy = room - int(problem.free_jobs[day])
        left = int(problem.spares[day]) - in_shop
        rows.append((base, view.date + dt.timedelta(days=day), room, busy, planned, left))
    return rows


def _rows(
    view: FleetView, base: str, problem: Problem, plan: Plan, predictions: pd.DataFrame
) -> list[tuple]:
    number = {name: i for i, name in enumerate(problem.aircraft)}
    rows = []
    for name, day in sorted(plan.starts.items(), key=lambda item: (item[1], item[0])):
        known = predictions.loc[name]
        ranges = [known[["p10"]].to_numpy(float), known[["p50"]].to_numpy(float)]
        ranges.append(known[["p90"]].to_numpy(float))
        flown = known[["flights_per_day"]].to_numpy(float) * day
        rows.append(
            (
                name,
                known["engine_key"],
                base,
                view.date + dt.timedelta(days=day),
                view.date + dt.timedelta(days=day + problem.swap_days),
                float(known["p10"]),
                float(known["p50"]),
                round(float(chance_of_failure(flown, *ranges)[0, 0]), 4),
                round(float(problem.start_cost[number[name], day]), 2),
            )
        )
    return rows
