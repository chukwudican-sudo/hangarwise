"""Check a plan against every hard limit, without trusting the planner.

Written separately from optimizer/plan.py on purpose. It shares no code with it, and counts every
limit day by day in the plainest way, so a mistake in the planner can't hide here as well.
"""

from optimizer.problem import Problem


def violations(problem: Problem, starts: dict[str, int]) -> list[str]:
    """Everything that is wrong with a plan. An empty list means it may be published."""
    found = []
    for name, day in starts.items():
        if name not in problem.aircraft:
            found.append(f"{name} can't be planned")
        if not 0 <= day < problem.horizon:
            found.append(f"{name} starts on day {day}, outside the horizon")
    for day in range(len(problem.free_jobs)):
        running = sum(1 for start in starts.values() if start <= day < start + problem.swap_days)
        if running > problem.free_jobs[day]:
            found.append(f"day {day}: {running} swaps, room for {problem.free_jobs[day]}")
        if running > problem.may_ground[day]:
            found.append(f"day {day}: {running} grounded, only {problem.may_ground[day]} allowed")
    for day in range(problem.horizon):
        used = sum(1 for start in starts.values() if start <= day)
        # An engine that comes off can be used again once the shop is done with it.
        returned = sum(1 for start in starts.values() if start + problem.shop_days <= day)
        if used > problem.spares[day] + returned:
            found.append(
                f"day {day}: {used} engines needed, {problem.spares[day] + returned} there"
            )
    return found


def impossible(problem: Problem) -> str:
    """Why not even an empty plan is allowed: limits that are already broken without any swap."""
    parts = []
    for name, limit in (
        ("aircraft available", problem.may_ground),
        ("crews or hangar slots", problem.free_jobs),
        ("spare engines", problem.spares),
    ):
        short = [(day, -int(value)) for day, value in enumerate(limit) if value < 0]
        if short:
            worst = max(missing for _, missing in short)
            parts.append(f"{name}: up to {worst} too few, from day {short[0][0]} to {short[-1][0]}")
    return "; ".join(parts)
