"""How big can a base get before the planner needs too long?

  python -m benchmarks.planner     writes docs/benchmarks/planner.json

The evenings are real ones from simulated validation fleets, with 30 aircraft per base. Bigger bases
are made by putting several of those evenings together: all their aircraft, and all their crews,
slots and spares. So the limits per aircraft stay the same, and only the size changes.

The backtest fleets aren't touched. Nothing is tuned here either, it only measures.
"""

import numpy as np
import pandas as pd

from benchmarks.results import context, save
from optimizer.costs import load_costs
from optimizer.plan import make_plan
from optimizer.policies import FlightCounter, Optimizer
from optimizer.predictions import KEY, Frozen, file_of, world_of
from optimizer.problem import Problem, Status
from optimizer.settings import load_settings
from optimizer.situation import Durations, PlannerSettings, base_problem
from simulator.config import load_config
from simulator.fleet import FleetView
from simulator.policies import simulate
from simulator.run import load_inputs

NAME = "planner"
SEEDS = (401, 402)
PER_BASE = 30
TOGETHER = (1, 2, 4, 8, 16, 32)
EVENINGS = 60


def together(problems: list[Problem]) -> Problem:
    """One big base instead of several small ones."""
    first = problems[0]
    if {(p.horizon, p.swap_days, p.shop_days) for p in problems} != {
        (first.horizon, first.swap_days, first.shop_days)
    }:
        raise ValueError("These bases don't have the same horizon or durations")
    return Problem(
        horizon=first.horizon,
        swap_days=first.swap_days,
        shop_days=first.shop_days,
        aircraft=tuple(f"{n}/{name}" for n, p in enumerate(problems) for name in p.aircraft),
        start_cost=np.concatenate([p.start_cost for p in problems]),
        skip_cost=np.concatenate([p.skip_cost for p in problems]),
        free_jobs=sum(p.free_jobs for p in problems),
        spares=sum(p.spares for p in problems),
        may_ground=sum(p.may_ground for p in problems),
    )


def evenings(seed: int) -> list[Problem]:
    """Every planning problem of one simulated validation fleet, all bases and all days."""
    config = load_config()
    world = world_of(load_inputs(), config, "validation", seed)
    table = pd.read_parquet(file_of(world), columns=[*KEY, "point", "p10", "p50", "p90"])
    parts = {
        "durations": Durations.of(config),
        "costs": load_costs(),
        "settings": PlannerSettings(**load_settings()["optimizer"]),
    }
    forecaster = Frozen(table, table)
    policy, flights_per_day = Optimizer(forecaster, **parts), FlightCounter()
    found: list[Problem] = []

    def watch(view: FleetView) -> list[str]:
        """Write down the same problems that the policy is about to solve, and let it go on."""
        seen = forecaster(view), flights_per_day(view)
        found.extend(base_problem(view, base, *seen, **parts) for base in view.bases["base"])
        return policy(view)

    simulate(world, watch)
    return found


def measure_size(problems: list[Problem], count: int, effort: float, seed: int) -> dict:
    """Plan many evenings of one size, each made of `count` real ones."""
    rng = np.random.default_rng(seed)
    plans, aircraft = [], []
    for _ in range(EVENINGS):
        chosen = [problems[i] for i in rng.choice(len(problems), count, replace=False)]
        problem = together(chosen)
        plans.append(make_plan(problem, seconds=effort))
        aircraft.append(len(problem.aircraft))
    seconds = np.array([plan.seconds for plan in plans])
    gaps = [plan.gap for plan in plans if plan.gap is not None]
    return {
        "base_size": count * PER_BASE,
        "aircraft_planned": round(float(np.mean(aircraft)), 1),
        "evenings": EVENINGS,
        "swaps_planned": round(float(np.mean([len(plan.starts) for plan in plans])), 1),
        "median_s": round(float(np.median(seconds)), 4),
        "p95_s": round(float(np.quantile(seconds, 0.95)), 4),
        "worst_s": round(float(seconds.max()), 4),
        "proved_best": sum(plan.status is Status.OPTIMAL for plan in plans),
        "worst_gap_percent": round(max(gaps), 4) if gaps else None,
        "fallbacks": sum(plan.is_fallback for plan in plans),
        "infeasible": sum(plan.status is Status.INFEASIBLE for plan in plans),
    }


def main() -> None:
    now = context("python -m benchmarks.planner")
    effort = PlannerSettings().effort
    problems = [problem for seed in SEEDS for problem in evenings(seed)]
    print(f"{len(problems)} real evenings", flush=True)
    rows = []
    for count in TOGETHER:
        rows.append(measure_size(problems, count, effort, seed=count))
        print(rows[-1], flush=True)
    save(NAME, {"context": now, "seeds": list(SEEDS), "effort": effort, "sizes": rows})


if __name__ == "__main__":
    main()
