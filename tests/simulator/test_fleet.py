"""The maintenance rules: engines, crews, hangar slots and spares.

These tests rebuild every limit from the written events, instead of trusting the simulator's own
counters. A bug in the counters would otherwise hide itself.
"""

import pandas as pd
import pytest

from simulator.fleet import FleetSimulator
from simulator.policies import fixed_interval, no_maintenance, simulate

POLICIES = {"none": no_maintenance, "every 20": fixed_interval(20), "every 35": fixed_interval(35)}


@pytest.fixture(scope="module", params=POLICIES)
def run(request, world):
    return simulate(world, POLICIES[request.param])


def day_of(times, config):
    return (pd.to_datetime(times).dt.normalize() - pd.Timestamp(config.start_date)).dt.days


def jobs_of(result, config):
    """Every hangar job as base, reason, start day and first day after it."""
    events = result.maintenance_events
    started = events[events["event_type"] == "swap_started"]
    length = started["reason"].map(
        {"planned": config.planned_swap_days, "failure": config.failure_repair_days}
    )
    start = day_of(started["event_time"], config)
    return started.assign(start=start, end=start + length)


def test_the_tests_see_real_action(world):
    """Guards the other tests: with nothing happening, they would all pass for no reason."""
    result = simulate(world, fixed_interval(35))
    counts = result.maintenance_events.groupby(["event_type", "reason"]).size()
    assert counts["failure", "failure"] >= 10
    assert counts["swap_started", "planned"] >= 10
    assert counts["swap_completed", "planned"] >= 10
    assert len(world.relocations) >= 5


def test_crews_and_hangar_slots_are_held_for_the_whole_job(run, config):
    jobs = jobs_of(run, config)
    limit = min(config.crews_per_base, config.hangar_slots_per_base)
    for _, here in jobs.groupby("base"):
        for day in range(config.days):
            busy = ((here["start"] <= day) & (day < here["end"])).sum()
            assert busy <= limit


def test_aircraft_never_flies_while_in_the_hangar(run, world, config):
    flown = run.flown.assign(day=day_of(run.flown["event_time"], config))
    ids = world.aircraft["aircraft_id"]
    for job in jobs_of(run, config).itertuples():
        mine = flown[ids[flown["aircraft"]].to_numpy() == job.aircraft_id]
        assert not mine["day"].between(job.start, job.end - 1).any()


def test_aircraft_returns_on_the_day_the_job_ends(run, config):
    jobs = jobs_of(run, config)
    events = run.maintenance_events
    done = events[events["event_type"] == "swap_completed"]
    done_days = set(zip(done["aircraft_id"], day_of(done["event_time"], config), strict=True))
    for job in jobs[jobs["end"] < config.days].itertuples():
        assert (job.aircraft_id, job.end) in done_days


def test_a_swap_starts_a_new_life_at_cycle_one(run):
    """Never a reset counter: cycles count up by one within a life, and a new life has a new ID."""
    flown = run.flown.sort_values(["aircraft", "event_time"])
    later = flown[flown["install_number"] > 1].groupby(["aircraft", "install_number"])["cycle"]
    assert (later.min() == 1).all()
    steps = flown.groupby(["aircraft", "install_number"])["cycle"].diff().dropna()
    assert (steps == 1).all()
    assert not flown.duplicated(["aircraft", "install_number", "cycle"]).any()


def test_engine_fails_exactly_at_its_failure_cycle_unless_swapped_first(run, world):
    truth = world.truth.set_index("engine_lifecycle_id")["failure_cycle"]
    events = run.maintenance_events
    failed = events[events["event_type"] == "failure"]
    assert (failed["cycles"] == failed["engine_lifecycle_id"].map(truth)).all()
    planned = events[(events["event_type"] == "swap_started") & (events["reason"] == "planned")]
    assert (planned["cycles"] < planned["engine_lifecycle_id"].map(truth)).all()
    ids = world.aircraft["aircraft_id"].to_numpy()
    flown = run.flown.groupby(["aircraft", "install_number"])["cycle"].max()
    for (aircraft, install), cycles in flown.items():
        assert cycles <= truth[f"{ids[aircraft]}-L{install:02d}"]


def test_spares_are_never_used_before_they_are_back(run, world, config):
    """Follow every physical engine: it can't be on two aircraft, or leave the shop early."""
    events = run.maintenance_events.assign(day=day_of(run.maintenance_events["event_time"], config))
    available_from = dict.fromkeys(world.spares["engine_serial"], 0)
    installed = dict(
        zip(world.aircraft["aircraft_id"], world.aircraft["engine_serial"], strict=True)
    )
    on_wing = set(installed.values())
    for event in events.itertuples():
        if event.event_type == "swap_started":
            assert installed[event.aircraft_id] == event.engine_serial
            on_wing.remove(event.engine_serial)
            available_from[event.engine_serial] = event.day + config.shop_days
        elif event.event_type == "swap_completed":
            length = (
                config.planned_swap_days
                if event.reason == "planned"
                else config.failure_repair_days
            )
            assert event.engine_serial not in on_wing
            assert available_from[event.engine_serial] <= event.day - length
            installed[event.aircraft_id] = event.engine_serial
            on_wing.add(event.engine_serial)


def test_a_repaired_engine_flies_again_as_a_new_life(world):
    result = simulate(world, fixed_interval(20))
    done = result.maintenance_events.query("event_type == 'swap_completed'")
    reused = done[done["engine_serial"].isin(world.aircraft["engine_serial"])]
    assert len(reused) > 0
    lives = result.flown.groupby("engine_serial")[["aircraft", "install_number"]].apply(
        lambda t: len(t.drop_duplicates())
    )
    assert lives.max() >= 2


def test_failed_aircraft_are_repaired_in_the_order_they_failed(run, config):
    events = run.maintenance_events
    for _, here in events[events["reason"] == "failure"].groupby("base"):
        failed = here[here["event_type"] == "failure"]["aircraft_id"].tolist()
        started = here[here["event_type"] == "swap_started"]["aircraft_id"].tolist()
        assert started == failed[: len(started)]


def test_a_policy_cannot_break_the_limits(world, config):
    """Ask for everything at once. Only what fits is started, and the rest is written down."""
    fleet = FleetSimulator(world)
    everyone = world.aircraft["aircraft_id"].tolist()
    fleet.step(everyone)
    result = fleet.result()
    started = result.maintenance_events.query("event_type == 'swap_started'")
    limit = min(config.crews_per_base, config.hangar_slots_per_base, config.spares_per_base)
    assert (started.groupby("base").size() == limit).all()
    assert len(started) + len(result.refused) == len(everyone)


def test_policy_view_holds_no_truth(world):
    view = FleetSimulator(world).view()
    for table in (view.aircraft, view.bases, view.in_shop, view.jobs):
        assert not {"failure_cycle", "subset", "unit", "start_cycle"} & set(table.columns)
    public = {"day", "date", "aircraft", "bases", "in_shop", "jobs"}
    assert set(vars(view)) == public


def test_relocated_aircraft_end_up_at_the_new_base(world):
    result = simulate(world, no_maintenance)
    moved = result.asset_events.query("change == 'relocated'")
    ids = world.aircraft["aircraft_id"]
    planned = {ids[m.aircraft]: m.new_base for m in world.relocations.itertuples()}
    assert len(moved) > 0
    assert all(planned[row.aircraft_id] == row.base for row in moved.itertuples())


def test_fewer_crews_never_means_more_jobs_at_once(world, config):
    result = simulate(world, fixed_interval(20), crews=1)
    assert result.daily["jobs"].max() == 1
    assert (result.daily["available"] <= result.daily["aircraft"]).all()
