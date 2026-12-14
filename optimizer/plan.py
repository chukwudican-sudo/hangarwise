"""Find the cheapest valid set of swaps for one base, with OR-Tools CP-SAT.

There is one yes/no variable per aircraft and start day. Every limit is a sum over those variables
for one day, so a swap counts on each day it runs, not only on the day it starts.
"""

import itertools

import numpy as np
from ortools.sat.python import cp_model

from optimizer.check import impossible, violations
from optimizer.problem import Plan, Problem, Status

# The solver only works with whole numbers. This keeps two decimals of every cost.
SCALE = 100


def solve(problem: Problem, seconds: float = 5.0, seed: int = 1) -> Plan:
    """The best plan within the limit. Infeasible if there is none, or none was found in time.

    The limit counts the solver's work, not seconds on the clock. So a busy computer finds the same
    plan as an idle one. The clock is only a safety net, far above it.
    """
    model = cp_model.CpModel()
    # Only days that beat leaving the engine alone. The others can't be part of a best plan, because
    # taking such a swap out makes the plan cheaper and only frees capacity.
    saving = problem.start_cost - problem.skip_cost[:, None]
    start = {(a, d): model.new_bool_var("") for a, d in np.argwhere(saving < 0).tolist()}
    by_aircraft: list[list] = [[] for _ in problem.aircraft]
    by_day: list[list] = [[] for _ in range(problem.horizon)]
    for (a, d), variable in start.items():
        by_aircraft[a].append(variable)
        by_day[d].append(variable)

    def started(length: int, day: int):
        """Number of swaps that started on this day or in the days before, length days in all."""
        days = by_day[max(0, day - length + 1) : day + 1]
        return cp_model.LinearExpr.sum(list(itertools.chain.from_iterable(days)))

    for variables in by_aircraft:
        model.add_at_most_one(variables)
    for day, (jobs, aircraft) in enumerate(zip(problem.free_jobs, problem.may_ground, strict=True)):
        model.add(started(problem.swap_days, day) <= min(int(jobs), int(aircraft)))
    for day, spares in enumerate(problem.spares):
        # Every swap takes a spare, and gives one back when the shop is done. So what counts is how
        # many engines are in the shop on this day.
        model.add(started(problem.shop_days, day) <= int(spares))

    # Cost of a plan = everything skipped, plus the difference for each swap that is planned.
    whole = np.floor(SCALE * saving + 0.5).astype(int)
    weights = [int(whole[key]) for key in start]
    model.minimize(cp_model.LinearExpr.weighted_sum(list(start.values()), weights))
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = seconds
    solver.parameters.max_time_in_seconds = 10 * seconds
    # One thread and a fixed seed make every run repeatable.
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = seed
    # These problems are small. Simplifying them first takes longer than solving them as they are.
    solver.parameters.cp_model_presolve = False
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return Plan(Status.INFEASIBLE, seconds=solver.wall_time, shortfall=impossible(problem))

    starts = {
        problem.aircraft[a]: d for (a, d), variable in start.items() if solver.value(variable)
    }
    skipped = float(problem.skip_cost.sum())
    total = skipped + solver.objective_value / SCALE
    bound = skipped + solver.best_objective_bound / SCALE
    return Plan(
        Status.OPTIMAL if status == cp_model.OPTIMAL else Status.FEASIBLE,
        starts,
        gap=100 * (total - bound) / max(abs(total), 1e-9),
        seconds=solver.wall_time,
    )


def most_urgent_first(problem: Problem) -> dict[str, int]:
    """Simple fallback: go through the engines, most to lose first, and take the best free day."""
    worst = problem.skip_cost - problem.start_cost.min(axis=1)
    starts: dict[str, int] = {}
    for a in sorted(range(len(problem.aircraft)), key=lambda a: (-worst[a], problem.aircraft[a])):
        if worst[a] <= 0:
            break
        for day in sorted(range(problem.horizon), key=lambda d: (problem.start_cost[a, d], d)):
            attempt = starts | {problem.aircraft[a]: day}
            if problem.start_cost[a, day] < problem.skip_cost[a] and not violations(
                problem, attempt
            ):
                starts = attempt
                break
    return starts


def make_plan(
    problem: Problem, yesterday: dict[str, int] | None = None, seconds: float = 5.0
) -> Plan:
    """A plan that has passed the independent check, or an infeasible answer with the shortfall.

    yesterday: yesterday's plan, with every start day already moved one day closer.
    """
    if shortfall := impossible(problem):
        return Plan(Status.INFEASIBLE, shortfall=shortfall)
    plan = solve(problem, seconds)
    if plan.status is not Status.INFEASIBLE and not violations(problem, plan.starts):
        return plan
    if yesterday:
        kept = {a: d for a, d in yesterday.items() if a in problem.aircraft and d >= 0}
        if kept and not violations(problem, kept):
            return Plan(Status.KEPT_YESTERDAY, kept, seconds=plan.seconds)
    simple = most_urgent_first(problem)
    if not violations(problem, simple):
        return Plan(Status.MOST_URGENT_FIRST, simple, seconds=plan.seconds)
    return Plan(Status.INFEASIBLE, seconds=plan.seconds, shortfall="no valid plan was found")
