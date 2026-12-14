"""The planner must find the best plan, and nothing invalid may ever get out."""

import itertools
from dataclasses import replace

import numpy as np
import pytest
from random_problems import COSTS, problem

from optimizer import plan as planner
from optimizer.check import impossible, violations
from optimizer.plan import make_plan, most_urgent_first, solve
from optimizer.problem import Plan, Status, cost_of
from optimizer.risk import chance_of_failure, expected_costs, flights_left


def tiny(seed):
    return problem(seed, aircraft=4, horizon=5, swap_days=2, shop_days=3)


def full_base(seed):
    return problem(seed, aircraft=30, horizon=30, swap_days=4, shop_days=10)


# --- Is it really the best plan? --------------------------------------------------------------


def cheapest_by_trying_everything(case):
    best = None
    for choice in itertools.product([None, *range(case.horizon)], repeat=len(case.aircraft)):
        starts = {a: d for a, d in zip(case.aircraft, choice, strict=True) if d is not None}
        if not violations(case, starts):
            cost = cost_of(case, starts)
            best = cost if best is None else min(best, cost)
    return best


@pytest.mark.parametrize("seed", range(25))
def test_planner_is_as_good_as_trying_every_possible_plan(seed):
    case = tiny(seed)
    plan = solve(case)
    assert plan.status is Status.OPTIMAL
    # Costs are rounded to two decimals for the solver, per aircraft.
    assert cost_of(case, plan.starts) == pytest.approx(
        cheapest_by_trying_everything(case), abs=0.01 * len(case.aircraft)
    )


def test_tiny_cases_are_not_trivial():
    """Guards the test above: the limits must matter, and some plans must hold several swaps."""
    sizes, limited = [], 0
    for seed in range(25):
        case = tiny(seed)
        sizes.append(len(solve(case).starts))
        free = replace(
            case,
            free_jobs=np.full_like(case.free_jobs, 99),
            spares=np.full_like(case.spares, 99),
            may_ground=np.full_like(case.may_ground, 99),
        )
        limited += cost_of(free, solve(free).starts) < cost_of(case, solve(case).starts) - 1
    assert max(sizes) >= 2 and limited >= 10


# --- Does it ever break a limit? --------------------------------------------------------------


@pytest.mark.parametrize("seed", range(20))
def test_no_plan_for_a_full_base_breaks_a_limit(seed):
    case = full_base(seed)
    plan = make_plan(case, seconds=1.0)
    assert plan.status in (Status.OPTIMAL, Status.FEASIBLE)
    assert violations(case, plan.starts) == []
    assert violations(case, most_urgent_first(case)) == []
    assert plan.gap is not None and plan.gap < 5


def test_the_same_problem_gives_the_same_plan():
    case = full_base(3)
    assert solve(case, seconds=0.5).starts == solve(case, seconds=0.5).starts


# --- Does the checker notice broken plans? ----------------------------------------------------


@pytest.fixture
def roomy():
    case = tiny(0)
    return replace(
        case,
        free_jobs=np.full(6, 2),
        spares=np.full(5, 2),
        may_ground=np.full(6, 2),
    )


@pytest.mark.parametrize(
    ("starts", "complaint"),
    [
        ({"AC-0": 0, "AC-1": 1, "AC-2": 1}, "room for 2"),
        ({"AC-0": 5}, "outside the horizon"),
        ({"AC-0": -1}, "outside the horizon"),
        ({"AC-99": 0}, "can't be planned"),
        ({"AC-0": 0, "AC-1": 0, "AC-2": 2}, "3 engines needed, 2 there"),
    ],
)
def test_checker_finds_broken_plans(roomy, starts, complaint):
    assert any(complaint in text for text in violations(roomy, starts))


def test_checker_counts_the_whole_job_and_returning_engines(roomy):
    assert violations(roomy, {"AC-0": 0, "AC-1": 0}) == []
    # Both engines are back from the shop on day 3, so two more swaps are possible then.
    assert violations(roomy, {"AC-0": 0, "AC-1": 0, "AC-2": 3, "AC-3": 3}) == []
    grounded = replace(roomy, may_ground=np.array([2, 0, 2, 2, 2, 2]))
    assert any("grounded" in text for text in violations(grounded, {"AC-0": 0}))


def test_checker_also_looks_at_the_days_after_the_horizon(roomy):
    """A swap started on the last day (4) still needs its crew on day 5."""
    late = replace(roomy, free_jobs=np.array([2, 2, 2, 2, 2, 0]))
    assert any("day 5" in text for text in violations(late, {"AC-0": 4}))
    assert violations(late, {"AC-0": 3}) == []


# --- When there is no good plan ---------------------------------------------------------------


@pytest.fixture
def no_solver(monkeypatch):
    """A solver that ran out of time without finding anything."""
    monkeypatch.setattr(planner, "solve", lambda *args: Plan(Status.INFEASIBLE, seconds=5.0))


def test_yesterdays_plan_is_kept_if_it_still_works(no_solver, roomy):
    plan = make_plan(roomy, yesterday={"AC-0": 1, "AC-9": 2, "AC-1": -1})
    assert plan.status is Status.KEPT_YESTERDAY and plan.is_fallback
    assert plan.starts == {"AC-0": 1}


def test_most_urgent_first_if_yesterdays_plan_no_longer_works(no_solver, roomy):
    busy = replace(roomy, free_jobs=np.array([0, 0, 1, 1, 1, 1]))
    plan = make_plan(busy, yesterday={"AC-0": 0})
    assert plan.status is Status.MOST_URGENT_FIRST
    assert violations(busy, plan.starts) == []


def test_impossible_limits_give_an_alert_and_never_a_plan(roomy):
    """More aircraft are already on the ground than allowed, whatever anyone plans."""
    short = replace(roomy, may_ground=np.array([-2, -1, 0, 1, 1, 1]))
    plan = make_plan(short, yesterday={"AC-0": 3})
    assert plan.status is Status.INFEASIBLE and plan.starts == {}
    assert "up to 2 too few, from day 0 to 1" in plan.shortfall
    assert impossible(roomy) == ""


def test_a_wrong_answer_from_the_solver_is_never_published(monkeypatch, roomy):
    wrong = Plan(Status.OPTIMAL, {"AC-0": 0, "AC-1": 0, "AC-2": 0})
    monkeypatch.setattr(planner, "solve", lambda *args: wrong)
    plan = make_plan(roomy)
    assert plan.status is Status.MOST_URGENT_FIRST
    assert violations(roomy, plan.starts) == []


def test_a_real_timeout_gives_a_checked_fallback():
    case = full_base(5)
    assert solve(case, seconds=1e-9).status is Status.INFEASIBLE
    plan = make_plan(case, seconds=1e-9)
    assert plan.status is Status.MOST_URGENT_FIRST and plan.starts
    assert violations(case, plan.starts) == []


# --- Risk and costs ---------------------------------------------------------------------------


def test_chance_of_failure_follows_the_predicted_range():
    one = [np.array([value]) for value in (20.0, 50.0, 90.0)]
    chance = chance_of_failure(np.array([0, 20, 35, 50, 90, 130, 500]), *one)[0]
    np.testing.assert_allclose(chance, [0, 0.1, 0.3, 0.5, 0.9, 1, 1], atol=1e-4)


def test_hardly_anything_fails_long_before_p10():
    """Measured on validation engines. Worn engines are less predictable than the others."""
    flights = np.array([20, 30, 40])
    healthy = chance_of_failure(flights, *(np.array([v]) for v in (40.0, 60.0, 90.0)))[0]
    assert healthy[0] < 0.001 and healthy[1] < 0.01 and healthy[2] == pytest.approx(0.1, abs=1e-4)
    worn = chance_of_failure(flights / 4, *(np.array([v]) for v in (10.0, 15.0, 25.0)))[0]
    assert worn[0] > 5 * healthy[0] and worn[2] == pytest.approx(0.1, abs=1e-4)


def test_chance_of_failure_never_goes_down():
    rng = np.random.default_rng(1)
    ranges = np.sort(rng.uniform(0, 80, (200, 3)), axis=1)
    ranges[:20, 0] = 0
    ranges[:5] = 0
    chance = chance_of_failure(np.linspace(0, 200, 400), *ranges.T)
    assert (np.diff(chance, axis=1) >= 0).all()
    assert (chance[:, 0] == 0).all() and (chance[:, -1] > 0.999).all()


def test_expected_flights_left_by_hand():
    # From P10 on, survival falls in straight lines: 10 flights from .9 to .5, 10 to .1, 10 to 0.
    left = flights_left(np.array([0.0, 10, 20, 25, 40, 99]), 10, 20, 30)
    np.testing.assert_allclose(left[1:], [7 + 3 + 0.5, 3.5, 1.5, 0, 0], atol=0.01)
    assert 10.5 + 9.5 < left[0] < 10.5 + 10


def test_expected_flights_left_matches_adding_it_up_flight_by_flight():
    rng = np.random.default_rng(2)
    steps = np.linspace(0, 400, 400_001)
    for ranges in np.sort(rng.uniform(1, 120, (10, 3)), axis=1):
        alive = 1 - chance_of_failure(steps, *(np.array([v]) for v in ranges))[0]
        for flights in (0, 7, 50, 130):
            slow = alive[steps >= flights].sum() * (steps[1] - steps[0])
            assert flights_left(np.array([float(flights)]), *ranges)[0] == pytest.approx(
                slow, abs=0.01
            )


def costs(p10, p50, p90, **options):
    one = [np.array([float(value)]) for value in (p10, p50, p90, 2)]
    start, skip = expected_costs(*one, 30, 4, 10, COSTS, **options)
    return start[0], skip[0]


def test_expected_costs_by_hand():
    """Two flights a day, P10, P50 and P90 of 20, 40 and 60. A failure costs 600, a swap 140."""
    start, skip = costs(20, 40, 60, waste_weight=0.0)
    # Day 10 is P10, day 20 is P50. Either the engine failed by then, or the swap goes ahead.
    assert start[0] == pytest.approx(140)
    assert start[10] == pytest.approx(0.1 * 600 + 0.9 * 140, abs=0.1)
    assert start[20] == pytest.approx(0.5 * 600 + 0.5 * 140, abs=0.1)
    # Not planned: 90% fail within the 30 days, the rest still needs a swap. The last 10% fail in
    # the ten days after that.
    assert skip == pytest.approx(0.9 * 600 + 0.1 * 140 + 0.1 * 600, abs=0.1)
    # Life thrown away comes on top. Expected flights left on day 20, with half the engines alive:
    # 20 flights while that falls from .5 to .1 (6), and 20 more while it falls to 0 (1).
    with_waste = costs(20, 40, 60)[0]
    assert with_waste[20] - start[20] == pytest.approx(0.44 * (6 + 1), abs=0.01)


def test_worn_engines_are_swapped_soon_and_healthy_ones_left_alone():
    start, skip = costs(8, 16, 25)
    assert start.argmin() <= 5 and start.min() < skip
    start, skip = costs(150, 190, 230)
    assert start.min() > skip


def test_an_engine_that_fails_just_after_the_horizon_is_not_forgotten():
    """It has about 33 days left and the plan covers 30. Skipping it must look risky."""
    _, with_tail = costs(62, 66, 70)
    _, without = costs(62, 66, 70, tail_days=0)
    assert with_tail > without + 200


def test_weights_move_the_best_day_the_right_way():
    early = costs(20, 40, 60, risk_weight=3.0)[0].argmin()
    late = costs(20, 40, 60, waste_weight=3.0)[0].argmin()
    assert early <= costs(20, 40, 60)[0].argmin() <= late and early < late
