"""The three policies on a small fleet: same limits for all, and no peeking at failure points."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from random_problems import COSTS

from optimizer import plan as plan_module
from optimizer.measure import measure
from optimizer.policies import FixedInterval, FlightCounter, Optimizer, Threshold
from optimizer.problem import Plan, Status
from optimizer.situation import (
    Durations,
    PlannerSettings,
    capacity,
    flight_rate,
    may_be_grounded,
    room_today,
)
from simulator.fleet import FLYING, WAITING, FleetSimulator, FleetView
from simulator.policies import no_maintenance, simulate


class Crystal:
    """A stand-in for the model: knows the truth, and blurs it. Only for tests."""

    def __init__(self, world, blur=6):
        self.fails_at, self.blur = (
            world.truth.set_index("engine_lifecycle_id")["failure_cycle"],
            blur,
        )

    def __call__(self, view):
        now = view.aircraft[(view.aircraft["status"] == FLYING) & (view.aircraft["cycles"] > 0)]
        left = now["engine_lifecycle_id"].map(self.fails_at) - now["cycles"]
        table = pd.DataFrame({"p50": left, "point": left})
        table["p10"], table["p90"] = (left - self.blur).clip(lower=0), left + self.blur
        return table.set_axis(now["aircraft_id"].to_numpy())


def planner(world, **options):
    settings = PlannerSettings(effort=0.5)
    return Optimizer(Crystal(world), Durations.of(world.config, **options), COSTS, settings)


@pytest.fixture(scope="module", params=["interval", "threshold", "optimizer"])
def policy(request, world):
    return {
        "interval": lambda: FixedInterval(35, COSTS),
        "threshold": lambda: Threshold(Crystal(world), "p10", 10, COSTS),
        "optimizer": lambda: planner(world),
    }[request.param]


def day_of(world, times):
    start = pd.Timestamp(world.config.start_date)
    return (pd.to_datetime(times).dt.normalize() - start).dt.days


# --- Every policy ---------------------------------------------------------------------------------


def moved_on_the_day(world, refused):
    """A refusal that nobody could foresee: the aircraft moved to another base that morning."""
    ids = world.aircraft["aircraft_id"]
    return {ids[m.aircraft] for m in world.relocations.itertuples()} >= set(refused["aircraft_id"])


def test_policies_never_ask_for_the_impossible(world, policy):
    result = simulate(world, policy())
    assert (result.maintenance_events["event_type"] == "swap_started").sum() > 5
    assert moved_on_the_day(world, result.refused)


def test_planned_swaps_never_take_too_many_aircraft_away(world, policy):
    """Failures can't be planned, but a planned swap may only start if enough aircraft are left."""
    result = simulate(world, policy())
    events = result.maintenance_events
    started = events[(events["event_type"] == "swap_started") & (events["reason"] == "planned")]
    moved = result.asset_events.query("change == 'relocated'")
    unforeseen = set(day_of(world, moved["event_time"]))
    daily, checked = result.daily.set_index(["day", "base"]), 0
    for key in zip(day_of(world, started["event_time"]), started["base"], strict=True):
        # Aircraft move after the decision of that morning, so the count per base can change.
        if key[0] in unforeseen:
            continue
        row, checked = daily.loc[key], checked + 1
        assert row["aircraft"] - row["available"] <= may_be_grounded(int(row["aircraft"]), COSTS)
    assert checked > 5


def test_the_same_run_twice_gives_the_same_result(world, policy):
    first, second = simulate(world, policy()), simulate(world, policy())
    pd.testing.assert_frame_equal(first.maintenance_events, second.maintenance_events)


def test_optimizer_prevents_most_failures_with_good_predictions(world):
    nothing = measure(world, simulate(world, no_maintenance), COSTS)
    planned = measure(world, simulate(world, planner(world)), COSTS)
    assert planned["failures"] < 0.3 * nothing["failures"]
    assert planned["cost"] < nothing["cost"]


# --- One policy at a time -------------------------------------------------------------------------


def test_fixed_interval_swaps_the_oldest_engines_first(world):
    view = FleetSimulator(world, crews=1).view()
    chosen = FixedInterval(1, COSTS)(view)
    table = view.aircraft.set_index("aircraft_id")
    assert len(chosen) == len(view.bases)
    for base, here in table.groupby("base"):
        mine = [name for name in chosen if table.at[name, "base"] == base]
        assert table.loc[mine, "cycles"].tolist() == [here["cycles"].max()]


def test_threshold_swaps_only_below_the_limit_and_the_worst_first(world):
    view = FleetSimulator(world, crews=1).view()
    predicted = Crystal(world)(view)["p10"]
    chosen = Threshold(Crystal(world), "p10", 15, COSTS)(view)
    assert chosen and (predicted[chosen] < 15).all()
    base = view.aircraft.set_index("aircraft_id")["base"]
    for name in chosen:
        here = predicted[predicted.index.map(base) == base[name]]
        assert predicted[name] == here.min()


def test_optimizer_falls_back_on_yesterdays_plan_one_day_later(world, monkeypatch):
    """The solver finds nothing from day 5 on. A swap planned for day 8 must still start then."""
    policy, fleet = planner(world), FleetSimulator(world)
    for _ in range(5):
        fleet.step(policy(fleet.view()))
    planned = {name: 4 + day for plan in policy._plans.values() for name, day in plan.items()}
    monkeypatch.setattr(plan_module, "solve", lambda *args: Plan(Status.INFEASIBLE))
    started = {}
    while fleet.day < 12:
        day = fleet.day
        for name in policy(fleet.view()):
            started[name] = day
        fleet.step([name for name, first in started.items() if first == day])
    log = pd.DataFrame(policy.log).query("day >= 5")
    kept = set(
        log.groupby("base").filter(lambda rows: (rows["status"] == "kept_yesterday").all())["base"]
    )
    base = world.aircraft.set_index("aircraft_id")["base"]
    expected = {n: d for n, d in planned.items() if 5 <= d < 12 and base[n] in kept}
    assert expected and expected.items() <= started.items()


def test_optimizer_writes_down_every_plan(world):
    policy = planner(world)
    simulate(world, policy)
    log = pd.DataFrame(policy.log)
    assert len(log) == world.config.days * len(world.config.bases)
    assert set(log["status"]) <= {str(status) for status in Status}
    assert log.loc[log["status"] == "optimal", "gap"].max() < 0.01
    assert (log.loc[log["status"] == "infeasible", "shortfall"] != "").all()
    assert (log.loc[log["status"] == "infeasible", "swaps"] == 0).all()


# --- What the planner believes about the coming days ----------------------------------------------


@pytest.mark.parametrize("changes", [{}, {"crews": 1}, {"shop_days": 4, "swap_days": 2}])
def test_expected_capacity_is_what_really_happens(world, changes):
    """Stop the fleet halfway, work out the coming days, then let the simulator show them.

    Only holds until the next failure or move, which nobody can know beforehand.
    """
    compared = waited = 0
    durations = Durations.of(world.config, **changes)
    for stop in range(2, world.config.days - 8):
        fleet = FleetSimulator(world, **changes)
        rule = FixedInterval(45, COSTS)
        while fleet.day < stop:
            fleet.step(rule(fleet.view()))
        view = fleet.view()
        expected = {b: capacity(view, b, 20, durations, COSTS) for b in view.bases["base"]}
        waiting = view.aircraft[view.aircraft["status"] == WAITING].groupby("base").size()
        maintenance, assets = len(fleet._maintenance_events), len(fleet._asset_events)
        while not fleet.finished:
            ahead = fleet.day - stop
            fleet.step([])
            if any(event["change"] == "relocated" for event in fleet._asset_events[assets:]):
                break
            for row in fleet.result().daily.query("day == @stop + @ahead").itertuples():
                jobs, spares, ground = expected[row.base]
                limit = changes.get("crews", world.config.crews_per_base)
                assert limit - row.jobs == jobs[ahead]
                assert row.spares == spares[ahead]
                allowed = may_be_grounded(row.aircraft, COSTS)
                assert allowed - (row.aircraft - row.available) == ground[ahead]
                compared += 1
                waited += waiting.get(row.base, 0) > 0
            if any(e["event_type"] == "failure" for e in fleet._maintenance_events[maintenance:]):
                break
    assert compared > 100 and waited > 0


@pytest.mark.parametrize("share", [0.7, 0.0])
def test_room_today_matches_the_first_day_of_the_plan(world, share):
    """With the 70% rule and without it. In these small bases it hides the other limits."""
    costs, seen, fleet = replace(COSTS, min_available_share=share), set(), FleetSimulator(world)
    while not fleet.finished:
        view, durations = fleet.view(), Durations.of(world.config)
        room = room_today(view, costs)
        for base in view.bases["base"]:
            jobs, spares, ground = capacity(view, base, 5, durations, costs)
            assert room[base] == max(0, min(jobs[0], spares[0], ground[0]))
            seen.add(int(room[base]))
        fleet.step([])
    assert len(seen) > 1


def test_waiting_repairs_get_the_first_crew_and_spare():
    """By hand. One crew, busy until day 2. No spare on the shelf, one back on day 3. Two wait."""
    view = FleetView(
        day=10,
        date=None,
        aircraft=pd.DataFrame(
            {
                "aircraft_id": [f"AC-{n}" for n in range(10)],
                "base": "YYZ",
                "status": [WAITING] * 2 + ["in_hangar"] + [FLYING] * 7,
            }
        ),
        bases=pd.DataFrame({"base": ["YYZ"], "free_crews": [0], "free_slots": [4], "spares": [0]}),
        in_shop=pd.DataFrame({"base": ["YYZ"], "back_on_day": [13]}),
        jobs=pd.DataFrame({"base": ["YYZ"], "end_day": [12]}),
    )
    durations = Durations(swap_days=2, repair_days=4, shop_days=6)
    jobs, spares, ground = capacity(view, "YYZ", 16, durations, COSTS)
    # First repair on days 3 to 6. Its engine is a spare again on day 9, and the second repair takes
    # it, on days 9 to 12. That one's engine is back on day 15.
    assert jobs.tolist() == [0, 0, 1, 0, 0, 0, 0, 1, 1, 0, 0, 0, 0, 1, 1, 1, 1]
    assert spares.tolist() == [0] * 15 + [1]
    assert ground.tolist() == [0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3]


def test_availability_limit_is_not_off_by_one():
    assert may_be_grounded(30, COSTS) == 9
    assert may_be_grounded(6, COSTS) == 1


def test_flight_counter_by_hand():
    """Only whole days with the same engine count. A day that ended in a failure doesn't."""

    def morning(*rows):
        columns = ["aircraft_id", "engine_lifecycle_id", "cycles", "status"]
        return SimpleNamespace(aircraft=pd.DataFrame(rows, columns=columns))

    counter = FlightCounter()
    counter(morning(("A", "A-1", 10, FLYING), ("B", "B-1", 50, FLYING), ("C", "C-1", 5, FLYING)))
    counter(morning(("A", "A-1", 13, FLYING), ("B", "B-1", 51, WAITING), ("C", "C-1", 7, FLYING)))
    rates = counter(
        morning(("A", "A-1", 16, FLYING), ("B", "B-1", 51, "in_hangar"), ("C", "C-2", 0, FLYING))
    )
    assert rates["A"] == pytest.approx((20 + 6) / 12)
    assert rates["B"] == 2.0
    assert rates["C"] == pytest.approx((20 + 2) / 11)


def test_flights_per_day_are_learned_from_days_that_could_be_flown(world):
    counter, fleet = FlightCounter(), FleetSimulator(world)
    while not fleet.finished:
        rates = counter(fleet.view())
        fleet.step([])
    flights = world.flights[world.flights["day"] >= 0]
    real = flights.groupby("aircraft").size() / world.config.days
    real.index = world.aircraft["aircraft_id"].loc[real.index]
    # Grounded aircraft learn less, but nobody is far off, and an aircraft that stood still for
    # weeks must not look like a slow one.
    assert (rates - real).abs().max() < 0.35
    assert np.corrcoef(rates, real.loc[rates.index])[0, 1] > 0.8
    assert flight_rate(np.array([0.0]), np.array([0.0])) == 2.0


# --- Measuring ------------------------------------------------------------------------------------


def test_metrics_by_counting_again(world, policy):
    """The same numbers, worked out aircraft by aircraft from the raw events."""
    result = simulate(world, policy())
    got = measure(world, result, COSTS)
    truth = world.truth.set_index(["aircraft_id", "install_number"])
    ids = world.aircraft["aircraft_id"].to_numpy()[result.flown["aircraft"]]
    lives = np.array(
        [f"{a}-L{n:02d}" for a, n in zip(ids, result.flown["install_number"], strict=True)]
    )
    failures = swaps = wasted = left = 0
    for name in world.aircraft["aircraft_id"]:
        mine = result.maintenance_events.query("aircraft_id == @name")
        engine = 1
        for event in mine.itertuples():
            if event.event_type == "failure":
                failures += 1
                assert event.cycles == truth.at[(name, engine), "failure_cycle"]
                engine += 1
            elif event.event_type == "swap_started" and event.reason == "planned":
                swaps += 1
                wasted += truth.at[(name, engine), "failure_cycle"] - event.cycles
                engine += 1
        life = truth.at[(name, engine), "engine_lifecycle_id"]
        flown = result.flown[lives == life]["cycle"]
        used = flown.max() if len(flown) else truth.at[(name, engine), "start_cycle"]
        left += truth.at[(name, engine), "failure_cycle"] - used
    down = int((result.daily["aircraft"] - result.daily["available"]).sum())
    assert (got["failures"], got["swaps"], got["wasted_life"]) == (failures, swaps, wasted)
    assert got["downtime"] == down and got["life_at_end"] == left
    assert got["cost"] == pytest.approx(100 * swaps + 500 * failures + 10 * down + 0.44 * wasted)
    assert got["availability"] == pytest.approx(1 - down / (len(world.aircraft) * 40))
