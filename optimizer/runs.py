"""Run many simulations side by side: one world, one policy and one set of assumptions each."""

import multiprocessing
import warnings
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache

import pandas as pd

from optimizer.costs import Costs, load_costs
from optimizer.measure import by_day, measure
from optimizer.policies import FixedInterval, Optimizer, Threshold
from optimizer.predictions import (
    KEY,
    Frozen,
    Retrained,
    file_of,
    first_model,
    load_training,
    load_world,
    world_of,
)
from optimizer.problem import Status
from optimizer.situation import Durations, PlannerSettings
from simulator.config import load_config
from simulator.policies import Policy, simulate
from simulator.run import load_inputs
from simulator.world import World

# Leaves room for everything else on a ten-core laptop.
PROCESSES = 6
ESTIMATES = ["point", "p10", "p50", "p90"]


@dataclass(frozen=True)
class Run:
    partition: str
    seed: int
    # "fixed_interval", "threshold" or "optimizer", with its tuned settings
    policy: str
    settings: dict
    retrain: bool = False
    # crews, shop_days, swap_days or repair_days, where they differ from config/simulation.yaml
    changes: dict = field(default_factory=dict)
    costs: Costs = field(default_factory=load_costs)
    # Copied into the result, to find this run back
    label: dict = field(default_factory=dict)
    # Also return what happened per day and base, for the dashboard
    days: bool = False


@lru_cache(maxsize=1)
def _inputs():
    return load_inputs(), load_config()


@lru_cache(maxsize=1)
def _world(partition: str, seed: int) -> World:
    return world_of(*_inputs(), partition, seed)


@lru_cache(maxsize=1)
def _frozen(partition: str, seed: int) -> Frozen:
    table = pd.read_parquet(file_of(_world(partition, seed)), columns=[*KEY, *ESTIMATES])
    return Frozen(table, table)


@lru_cache(maxsize=1)
def _first_model():
    training = load_training()
    return training, first_model(training)


def make_policy(run: Run) -> Policy:
    if run.policy == "fixed_interval":
        return FixedInterval(costs=run.costs, **run.settings)
    if run.retrain:
        features, _ = load_world(_world(run.partition, run.seed))
        forecaster = Retrained(features, *_first_model())
    else:
        forecaster = _frozen(run.partition, run.seed)
    if run.policy == "threshold":
        return Threshold(forecaster, costs=run.costs, **run.settings)
    if run.policy == "optimizer":
        durations = Durations.of(load_config(), **run.changes)
        return Optimizer(forecaster, durations, run.costs, PlannerSettings(**run.settings))
    raise ValueError(f"Unknown policy {run.policy}")


def execute(run: Run) -> dict:
    """One simulation from the first to the last day. Returns its metrics."""
    warnings.filterwarnings("ignore", category=UserWarning, module="mlflow")
    world, policy = _world(run.partition, run.seed), make_policy(run)
    result = simulate(world, policy, **run.changes)
    row = {"seed": run.seed, "policy": run.policy, "retrain": run.retrain, **run.label}
    row |= measure(world, result, run.costs)
    if isinstance(policy, Optimizer):
        log = pd.DataFrame(policy.log)
        fallback = log["status"].isin([Status.KEPT_YESTERDAY, Status.MOST_URGENT_FIRST])
        row |= {
            "plans": len(log),
            "fallback_days": int(fallback.sum()),
            "infeasible_days": int((log["status"] == Status.INFEASIBLE).sum()),
            "not_proved_best": int((log["status"] == Status.FEASIBLE).sum()),
            "worst_gap": float(log["gap"].max()),
            "mean_seconds": float(log["seconds"].mean()),
            "worst_seconds": float(log["seconds"].max()),
        }
    if run.days:
        row["days"] = by_day(world, result, run.costs)
    if run.retrain:
        history = policy.forecaster.log
        row |= {
            "retrained": len(history),
            "promoted": sum(entry["promoted"] for entry in history),
            "learned_failures": history[-1]["failures"] if history else 0,
        }
    return row


def execute_all(runs: Iterable[Run], processes: int = PROCESSES) -> pd.DataFrame:
    """All runs, spread over several processes. Results come in the order of the runs."""
    # Runs of the same world next to each other, because every process remembers its last world.
    runs = list(runs)
    order = sorted(range(len(runs)), key=lambda i: (runs[i].partition, runs[i].seed, i))
    rows: dict[int, dict] = {}
    # "spawn" starts clean processes. Forked ones can hang after XGBoost has used its threads.
    with multiprocessing.get_context("spawn").Pool(processes) as pool:
        results = pool.imap(execute, [runs[i] for i in order], chunksize=1)
        for done, (i, row) in enumerate(zip(order, results, strict=True), start=1):
            rows[i] = row
            if done % 25 == 0 or done == len(runs):
                print(f"{done} of {len(runs)} runs done", flush=True)
    return pd.DataFrame([rows[i] for i in range(len(runs))])


def with_settings(run: Run, **settings) -> Run:
    return replace(run, settings=run.settings | settings)
