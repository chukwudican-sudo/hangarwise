"""The checks must find what the simulator broke, and nothing else."""

import datetime as dt
import shutil
from pathlib import Path

import pandas as pd
import pytest
from test_silver_readings import days, silver, table_hash

from pipelines.bronze import load_bronze
from pipelines.daily import run_day, update_silver
from quality.checks import run_checks
from quality.gate import GateClosed, open_problems
from quality.limits import load_limits
from simulator.faults import base_at_flight
from simulator.landing import deliver_correction
from simulator.policies import fixed_interval
from simulator.run import run_simulation, write_simulation

KEY = ["engine_lifecycle_id", "cycle"]


@pytest.fixture(scope="module")
def limits(inputs):
    """The real limits, but with healthy values learned from the made-up train engines."""
    real = load_limits()
    models = {"FD001": "SIM-100", "FD002": "SIM-200", "FD003": "SIM-300", "FD004": "SIM-400"}
    hot = {sensor for _, _, sensor, _ in real.healthy_temperatures}
    stats = inputs.stats[inputs.stats["sensor"].isin(hot)]
    runs = inputs.runs[inputs.runs["longest_run"] < real.stuck_after_flights]
    return type(real)(
        **vars(real)
        | {
            "lively_sensors": tuple((models[r.subset], r.sensor) for r in runs.itertuples()),
            "healthy_temperatures": tuple(
                (models[r.subset], int(r.regime), r.sensor, float(r.mean))
                for r in stats.itertuples()
            ),
        }
    )


def fill(spark, layout, folder, config, limits):
    """Load a whole simulated run and check every day, without stopping at the gate."""
    shutil.copytree(folder / "landing", layout.landing, dirs_exist_ok=True)
    load_bronze(spark, layout, str(config.start_date))
    for day in days(config):
        update_silver(spark, layout, day)
        run_checks(spark, layout, day, limits)


@pytest.fixture(scope="module")
def checked(spark, make_layout, tmp_path_factory, inputs, simulation, config, limits):
    folder = tmp_path_factory.mktemp("dq") / "run"
    write_simulation(folder, inputs, simulation, {})
    layout = make_layout()
    fill(spark, layout, folder, config, limits)
    return layout


@pytest.fixture(scope="module")
def results(spark, checked):
    return silver(spark, checked, "dq_results").assign(
        day=lambda t: pd.to_datetime(t["arrival_date"]).dt.date
    )


@pytest.fixture(scope="module")
def log(simulation):
    """The fault log with the base of every affected reading."""
    base = base_at_flight(simulation.clean, simulation.fleet.asset_events)
    bases = simulation.clean[KEY].assign(base=base)
    return simulation.delivery.log.merge(bases, on=KEY)


def base_days(log, fault_type):
    part = log[log["fault_type"] == fault_type]
    return set(part[["base", "event_date"]].itertuples(index=False, name=None))


def failed(results, check):
    part = results[(results["check_name"] == check) & ~results["passed"]]
    return set(part[["scope", "day"]].itertuples(index=False, name=None))


@pytest.mark.parametrize(
    ("check", "fault"), [("unit_drift", "unit_drift"), ("volume", "volume_anomaly")]
)
def test_stopping_problems_are_found_at_the_right_base_and_day(results, log, check, fault):
    injected = base_days(log, fault)
    assert len(injected) >= 2
    assert failed(results, check) == injected


def test_every_empty_value_is_flagged_and_nothing_else(spark, checked, log):
    flags = silver(spark, checked, "sensor_flags").query("reason == 'dropout'")
    injected = log[log["fault_type"] == "sensor_dropout"]
    assert len(injected) > 0
    columns = [*KEY, "sensor"]
    assert set(flags[columns].itertuples(index=False, name=None)) == set(
        injected[columns].itertuples(index=False, name=None)
    )


def test_every_stuck_value_is_flagged_and_nothing_else(spark, checked, log):
    flags = silver(spark, checked, "sensor_flags").query("reason == 'stuck'")
    injected = log[log["fault_type"] == "stuck_sensor"]
    assert len(injected) > 0
    columns = [*KEY, "sensor"]
    assert set(flags[columns].itertuples(index=False, name=None)) == set(
        injected[columns].itertuples(index=False, name=None)
    )


def test_unknown_column_is_reported_on_its_day(results, log):
    drift = log[log["fault_type"] == "schema_drift"]
    assert {day for _, day in failed(results, "unexpected_columns")} == set(drift["event_date"])


def test_every_check_reports_every_day_even_when_all_is_well(results, config):
    for check, rows in results.groupby("check_name"):
        assert rows["day"].nunique() == config.days, check


def test_info_rows_never_fail(results):
    info = results[results["severity"] == "info"]
    assert info["passed"].all()
    assert info.loc[info["check_name"] == "late_readings", "rows_affected"].sum() > 0


def test_rerunning_a_day_changes_nothing(spark, checked, config, limits):
    names = ("dq_results", "sensor_flags")
    before = [table_hash(silver(spark, checked, name).astype(str)) for name in names]
    for day in (days(config)[2], days(config)[8]):
        run_checks(spark, checked, day, limits)
    assert before == [table_hash(silver(spark, checked, name).astype(str)) for name in names]


def test_a_clean_fleet_fails_no_check(spark, make_layout, tmp_path, inputs, config, limits):
    clean = run_simulation(inputs, config, 5, "backtest", fixed_interval(35), {})
    write_simulation(tmp_path / "run", inputs, clean, {})
    layout = make_layout()
    fill(spark, layout, tmp_path / "run", config, limits)
    table = silver(spark, layout, "dq_results")
    assert len(table) > 100
    assert table[~table["passed"]].empty
    assert silver(spark, layout, "sensor_flags").empty


def test_gate_closes_and_opens_again_after_a_corrected_file(
    spark, make_layout, tmp_path, inputs, config, limits, many_faults
):
    """The whole story: a bad day stops the pipeline, a fix arrives, and it continues."""
    only_drift = {"unit_drift": many_faults["unit_drift"] | {"count": 1}}
    simulation = run_simulation(inputs, config, 5, "backtest", fixed_interval(35), only_drift)
    folder, layout = tmp_path / "run", make_layout()
    write_simulation(folder, inputs, simulation, {})
    shutil.copytree(folder / "landing", layout.landing, dirs_exist_ok=True)
    bad = simulation.delivery.log["event_date"].iloc[0]
    start = str(config.start_date)

    load_bronze(spark, layout, start)
    earlier = [day for day in days(config) if day < str(bad)]
    update_silver(spark, layout, *earlier)
    run_day(spark, layout, start, earlier[-1], limits)
    with pytest.raises(GateClosed, match="unit_drift"):
        run_day(spark, layout, start, str(bad), limits)
    # The next day's data is fine, but yesterday's problem is still open.
    next_day = str(bad + dt.timedelta(days=1))
    with pytest.raises(GateClosed, match=str(bad)):
        run_day(spark, layout, start, next_day, limits)

    arrival = pd.Timestamp(bad) + pd.Timedelta(days=1, hours=6)
    deliver_correction(folder, Path(layout.landing), "unit_drift-001", arrival)
    run_day(spark, layout, start, next_day, limits)
    assert open_problems(spark, layout, next_day) == []

    fixed = silver(spark, layout).merge(simulation.delivery.log[KEY], on=KEY)
    clean = fixed.merge(simulation.clean, on=KEY, suffixes=("", "_clean"))
    assert len(clean) > 0 and clean["corrected"].all()
    assert (clean["sensor_02"] == clean["sensor_02_clean"]).all()


def test_gate_stays_closed_when_the_aircraft_are_unknown(
    spark, make_layout, checked, config, limits
):
    """Without the asset table nothing can be checked per base. That must stop the pipeline."""
    layout = make_layout()
    history = Path(checked.landing) / "history"
    shutil.copytree(history, Path(layout.landing) / "history", dirs_exist_ok=True)
    start = str(config.start_date)
    with pytest.raises(GateClosed, match="unknown_aircraft"):
        run_day(spark, layout, start, start, limits)


def test_every_reading_is_checked_by_exactly_one_day(spark, checked, results):
    """History too. A reading that no day is responsible for would never be checked at all."""
    total = spark.table(checked.table("silver", "sensor_readings")).count()
    rows = results[results["check_name"] == "unknown_aircraft"]
    assert rows["rows_checked"].sum() == total
