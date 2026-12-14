"""From gold tables alone, the pipeline has to see the same fleet as the simulator's policies."""

import datetime as dt
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from gold_tables import events_until, snapshot_of
from random_problems import COSTS

from optimizer.problem import Status
from optimizer.replay_check import broken_limits, differences
from optimizer.scenario import Scenario, scenario_table, scenarios
from optimizer.situation import Durations, PlannerSettings, capacity
from optimizer.tonight import (
    CAPACITY_SCHEMA,
    PLAN_SCHEMA,
    STATUS_SCHEMA,
    names,
    plan_tonight,
    tomorrow_morning,
)
from simulator.fleet import FLYING, FleetSimulator
from simulator.policies import fixed_interval

SETTINGS = PlannerSettings(effort=0.5)


@pytest.fixture(scope="module")
def evenings(world):
    """The simulator's own view of every morning, and the finished run."""
    fleet, views, rule = FleetSimulator(world), [], fixed_interval(45)
    while not fleet.finished:
        view = fleet.view()
        views.append(view)
        fleet.step(rule(view))
    return views, fleet.result()


def test_gold_tables_give_the_same_view_as_the_simulator(world, evenings):
    views, result = evenings
    config, jobs, failures = world.config, 0, 0
    for day in range(config.days - 1):
        real = views[day + 1]
        date = config.start_date + dt.timedelta(days=day)
        got = tomorrow_morning(
            snapshot_of(world, result, day), events_until(world, result, day), config, date
        )
        assert (got.day, got.date) == (real.day, real.date)
        mine = got.aircraft.set_index("aircraft_id")
        theirs = real.aircraft.set_index("aircraft_id").loc[mine.index]
        assert len(mine) == len(real.aircraft)
        assert (mine["status"] == theirs["status"]).all()
        assert (mine["base"] == theirs["base"]).all()
        flying = mine["status"] == FLYING
        assert (mine.loc[flying, "cycles"] == theirs.loc[flying, "cycles"]).all()
        pd.testing.assert_frame_equal(got.bases, real.bases, check_dtype=False)
        order = ["base", "end_day", "aircraft_id"]
        pd.testing.assert_frame_equal(
            got.jobs.sort_values(order, ignore_index=True),
            real.jobs.sort_values(order, ignore_index=True),
            check_dtype=False,
        )
        back = [sorted(map(tuple, v.in_shop[["base", "back_on_day"]].values)) for v in (got, real)]
        assert back[0] == back[1]
        jobs += len(got.jobs)
        failures += (mine["status"] == "waiting_for_repair").sum()
    assert jobs > 50 and failures > 3


@pytest.fixture
def tonight(world, evenings):
    """Evening 20, with made-up predictions: some engines are nearly finished."""
    _, result = evenings
    snapshot, events = snapshot_of(world, result, 20), events_until(world, result, 20)
    flying = snapshot[(snapshot["status"] == "flying") & (snapshot["last_cycle"] > 0)]
    rng = np.random.default_rng(3)
    p10 = rng.uniform(0, 80, len(flying))
    predictions = pd.DataFrame(
        {"p10": p10, "p50": p10 + 15, "p90": p10 + 40, "flights_per_day": 2.0, "engine_key": "K"},
        index=flying["aircraft_id"].to_numpy(),
    )

    def run(scenario, **options):
        date = world.config.start_date + dt.timedelta(days=20)
        view = tomorrow_morning(snapshot, events, world.config, date, scenario)
        tables = plan_tonight(view, predictions, world.config, COSTS, SETTINGS, scenario, **options)
        return view, *tables

    return run


def test_every_scenario_gives_a_checked_plan(world, tonight):
    """Check again with a fresh problem, from the rows that would be published."""
    planned = {}
    for scenario in scenarios():
        view, plans, status, limits = tonight(scenario)
        assert list(plans.columns) == names(PLAN_SCHEMA)
        assert list(status.columns) == names(STATUS_SCHEMA)
        assert set(status["base_key"]) == {base.code for base in world.config.bases}
        assert (status["scenario_key"] == scenario.key).all()
        assert (plans["date_key"] == 20260121).all() and not plans.duplicated("aircraft_id").any()
        durations = Durations.of(world.config, shop_days=scenario.shop_days)
        for base, rows in plans.groupby("base_key"):
            jobs, spares, ground = capacity(view, base, SETTINGS.horizon, durations, COSTS)
            starts = [(day - view.date).days for day in rows["start_date"]]
            length = {
                (b - a).days for a, b in zip(rows["start_date"], rows["end_date"], strict=True)
            }
            assert length == {world.config.planned_swap_days} and min(starts) >= 0
            for day in range(len(jobs)):
                running = sum(s <= day < s + world.config.planned_swap_days for s in starts)
                assert running <= min(jobs[day], ground[day])
            for day in range(SETTINGS.horizon):
                back = sum(s + scenario.shop_days <= day for s in starts)
                assert sum(s <= day for s in starts) <= spares[day] + back
        planned[scenario.key] = len(plans)

        # The published limits tell the same story: never more work than room, never a spare short.
        assert list(limits.columns) == names(CAPACITY_SCHEMA)
        assert len(limits) == SETTINGS.horizon * len(world.config.bases)
        assert (limits["room"] == min(scenario.crews, world.config.hangar_slots_per_base)).all()
        assert (limits["busy"] + limits["planned"] <= limits["room"]).all()
        assert (limits["spares_left"] >= 0).all()
        assert limits["planned"].sum() <= len(plans) * world.config.planned_swap_days
    assert planned["c3-s10"] > 5


def test_the_planner_knows_the_scenario(tonight, monkeypatch):
    from optimizer import tonight as module

    problems, real = [], module.make_plan
    monkeypatch.setattr(
        module, "make_plan", lambda problem, *rest: problems.append(problem) or real(problem, *rest)
    )
    tonight(Scenario(3, 20))
    assert problems and {problem.shop_days for problem in problems} == {20}
    assert {problem.swap_days for problem in problems} == {4}


def test_fewer_crews_never_make_the_plan_cheaper(tonight, world):
    """The wow of the dashboard: go from 3 crews to 2 and 1, and see what it costs."""
    expected = []
    for crews in (3, 2, 1):
        _, plans, *_ = tonight(Scenario(crews, 10))
        expected.append(len(plans))
    assert expected[0] >= expected[1] >= expected[2]


def test_a_what_if_with_fewer_crews_leaves_running_work_alone(world, evenings):
    _, result = evenings
    date = world.config.start_date + dt.timedelta(days=20)
    snapshot, events = snapshot_of(world, result, 20), events_until(world, result, 20)
    usual = tomorrow_morning(snapshot, events, world.config, date)
    fewer = tomorrow_morning(snapshot, events, world.config, date, Scenario(1, 10))
    pd.testing.assert_frame_equal(usual.jobs, fewer.jobs)
    busiest = usual.jobs.groupby("base").size().idxmax()
    jobs, _, _ = capacity(fewer, busiest, 30, Durations.of(world.config), COSTS)
    assert usual.jobs.groupby("base").size().max() > 1
    assert jobs[0] == 0 and jobs.max() <= 1 and jobs.min() >= 0


def test_yesterdays_plan_moves_one_day_closer(tonight, monkeypatch):
    """If the solver fails, yesterday's plan is used, with the same dates as yesterday."""
    scenario = Scenario(3, 10)
    _, before, *_ = tonight(scenario)
    later = before[before["start_date"] > before["start_date"].min()]
    from optimizer import plan as planner
    from optimizer.problem import Plan

    monkeypatch.setattr(planner, "solve", lambda *args: Plan(Status.INFEASIBLE))
    _, kept, status, _ = tonight(scenario, yesterday=later)
    same = status[status["status"] == "kept_yesterday"]["base_key"]
    assert len(same)
    columns = ["aircraft_id", "start_date"]
    mine = kept[kept["base_key"].isin(same)][columns].sort_values(columns, ignore_index=True)
    theirs = later[later["base_key"].isin(same)][columns].sort_values(columns, ignore_index=True)
    pd.testing.assert_frame_equal(mine, theirs)


def test_impossible_problems_are_reported_without_a_plan(tonight, monkeypatch):
    from optimizer import situation

    monkeypatch.setattr(situation, "may_be_grounded", lambda aircraft, costs: -1)
    _, plans, status, _ = tonight(Scenario(3, 10))
    assert plans.empty and (status["status"] == "infeasible").all()
    assert status["shortfall"].str.contains("aircraft available").all()


def test_scenario_table(config):
    table = scenario_table(config)
    assert len(table) == 15 and table["scenario_key"].is_unique
    assert table[table["is_default"]]["scenario_key"].tolist() == ["c3-s10"]


def test_unknown_or_double_aircraft_stop_the_plan(world, evenings):
    _, result = evenings
    date = world.config.start_date + dt.timedelta(days=20)
    snapshot, events = snapshot_of(world, result, 20), events_until(world, result, 20)
    with pytest.raises(ValueError, match="Unknown status"):
        tomorrow_morning(snapshot.assign(status="lost"), events, world.config, date)
    hangar = events[events["event_type"] == "swap_started"].tail(1)
    extra = pd.DataFrame(
        {
            "aircraft_id": hangar["aircraft_id"],
            "base": hangar["base"],
            "status": "flying",
            "last_cycle": 5,
        }
    )
    with pytest.raises(ValueError, match="in the hangar"):
        tomorrow_morning(pd.concat([snapshot, extra]), events, world.config, date)


# --- The check against the simulator --------------------------------------------------------------


def test_replay_check_notices_lost_events(world, evenings):
    """Exactly what once went wrong: swaps that had started were missing from gold."""
    views, result = evenings
    date = world.config.start_date + dt.timedelta(days=20)
    snapshot, events = snapshot_of(world, result, 20), events_until(world, result, 20)
    good = tomorrow_morning(snapshot, events, world.config, date)
    assert differences(good, views[21]) == []
    lost = events[events["event_type"] != "swap_started"]
    assert (
        "missing" in differences(tomorrow_morning(snapshot, lost, world.config, date), views[21])[0]
    )


@pytest.mark.parametrize(
    ("column", "value", "words"),
    [("status", "in_hangar", "status"), ("base", "XXX", "base"), ("cycles", 9999, "flights")],
)
def test_replay_check_notices_a_wrong_aircraft(evenings, column, value, words):
    real = evenings[0][21]
    wrong = real.aircraft.copy()
    flying = wrong.index[wrong["status"] == FLYING][0]
    wrong.loc[flying, column] = value
    assert words in differences(replace(real, aircraft=wrong), real)[0]


def test_replay_check_notices_a_plan_that_breaks_limits(tonight, world):
    view, plans, *_ = tonight(Scenario(3, 10))
    rows = plans.assign(start_date=plans["start_date"].astype(str))
    assert broken_limits(view, rows, world.config) == 0
    together = rows.assign(start_date=rows["start_date"].min())
    assert broken_limits(view, together, world.config) > 0
