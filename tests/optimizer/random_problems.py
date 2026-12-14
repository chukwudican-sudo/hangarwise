"""Random planning problems, from tiny ones that can be solved by hand to a full base."""

import numpy as np

from optimizer.costs import Costs
from optimizer.problem import Problem
from optimizer.risk import expected_costs

COSTS = Costs(
    planned_swap=100,
    failure_repair=500,
    downtime_per_day=10,
    wasted_flight=0.44,
    min_available_share=0.7,
)


def problem(seed: int, aircraft: int, horizon: int, swap_days: int, shop_days: int) -> Problem:
    rng = np.random.default_rng(seed)
    p10 = rng.uniform(0, 60, aircraft)
    p50 = p10 + rng.uniform(1, 40, aircraft)
    p90 = p50 + rng.uniform(1, 60, aircraft)
    start, skip = expected_costs(
        p10, p50, p90, rng.uniform(1.6, 2.4, aircraft), horizon, swap_days, 10, COSTS
    )
    days = horizon + swap_days - 1
    crews = int(rng.integers(1, 4))
    busy = np.sort(rng.integers(0, crews + 1, days))[::-1]
    spares = np.cumsum(rng.random(horizon) < 0.3) + int(rng.integers(0, 3))
    return Problem(
        horizon=horizon,
        swap_days=swap_days,
        shop_days=shop_days,
        aircraft=tuple(f"AC-{n}" for n in range(aircraft)),
        start_cost=start,
        skip_cost=skip,
        free_jobs=crews - busy,
        spares=spares,
        may_ground=rng.integers(1, 4, days),
    )
