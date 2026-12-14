"""Every problem must be exactly what the log says, and nothing else may be touched."""

import re

import numpy as np
import pandas as pd
import pytest

from simulator.config import load_sensors
from simulator.faults import LEGITIMATE, ORDER, RANKINE_TO_KELVIN, base_at_flight
from simulator.policies import fixed_interval
from simulator.readings import READING_COLUMNS
from simulator.run import run_simulation
from simulator.source import SENSORS

KEYS = ["engine_lifecycle_id", "cycle"]
VALUES = [name for name in READING_COLUMNS if name not in KEYS]


def arrival_of(files: pd.Series) -> pd.Series:
    return pd.to_datetime(files.str.extract(r"readings_(\d{8}T\d{4})Z")[0], format="%Y%m%dT%H%M")


@pytest.fixture(scope="module")
def rows(simulation):
    table = simulation.delivery.rows
    return table.assign(arrival=arrival_of(table["file"]))


@pytest.fixture(scope="module")
def clean(simulation):
    return simulation.clean.set_index(KEYS)


@pytest.fixture(scope="module")
def log(simulation):
    return simulation.delivery.log


def delivered(rows, log, fault_type):
    """The delivered rows of all readings with this problem."""
    keys = log.loc[log["fault_type"] == fault_type, [*KEYS, "fault_id", "sensor"]]
    return rows.merge(keys, on=KEYS)


def assert_like_clean(table, clean, except_for=()):
    """Same values as the clean data. except_for: sensors that are allowed to differ."""
    original = clean.loc[pd.MultiIndex.from_frame(table[KEYS])]
    for name in VALUES:
        if name not in except_for:
            assert (table[name].to_numpy() == original[name].to_numpy()).all(), name


def test_every_problem_type_is_there(log):
    assert set(log["fault_type"]) == set(ORDER)
    assert (log.groupby("fault_type")["fault_id"].nunique() >= 2).all()
    assert (log["kind"].eq("legitimate") == log["fault_type"].isin(LEGITIMATE)).all()


def test_no_reading_has_two_problems(log):
    assert not log.duplicated(KEYS).any()


def test_everything_outside_the_log_is_untouched(rows, clean, log):
    """This is what makes the log trustworthy: nothing was changed that isn't written down."""
    damaged = pd.MultiIndex.from_frame(log[KEYS])
    index = pd.MultiIndex.from_frame(rows[KEYS])
    rest = rows[~index.isin(damaged)]
    assert not rest.duplicated(KEYS).any()
    assert len(rest) == len(clean) - len(damaged)
    assert_like_clean(rest, clean)
    on_time = rest["event_time"].dt.ceil("60min")
    assert (rest["arrival"] == on_time).all()


def test_log_names_the_file_that_holds_the_problem(rows, log):
    in_files = set(rows[[*KEYS, "file"]].itertuples(index=False, name=None))
    named = log[log["file"].notna()]
    assert all(key in in_files for key in named[[*KEYS, "file"]].itertuples(index=False, name=None))
    assert set(log.loc[log["file"].isna(), "fault_type"]) == {"volume_anomaly"}


def test_duplicate_file_is_an_exact_copy_under_another_name(rows, clean, log):
    table = delivered(rows, log, "duplicate_file")
    assert (table.groupby(KEYS).size() == 2).all()
    assert_like_clean(table, clean)
    for _, problem in table.groupby("fault_id"):
        contents = [set(part["engine_lifecycle_id"]) for _, part in problem.groupby("file")]
        assert len(contents) == 2 and contents[0] == contents[1]
        first = problem.sort_values("arrival")["file"].iloc[0]
        assert len(rows[rows["file"] == first]) == len(problem) / 2


def test_conflicting_duplicate_arrives_later_with_other_values(rows, clean, log):
    table = delivered(rows, log, "conflicting_duplicate").sort_values("arrival")
    first, second = table.drop_duplicates(KEYS), table[table.duplicated(KEYS)]
    assert len(first) == len(second) > 0
    assert_like_clean(first, clean)
    original = clean.loc[pd.MultiIndex.from_frame(second[KEYS])]
    assert (second["sensor_09"].to_numpy() != original["sensor_09"].to_numpy()).all()
    both = first.merge(second, on=KEYS, suffixes=("_first", "_second"))
    assert (both["arrival_first"] < both["arrival_second"]).all()


def test_sensor_dropout_empties_only_that_sensor(rows, clean, log):
    for sensor, table in delivered(rows, log, "sensor_dropout").groupby("sensor"):
        assert table[sensor].isna().all()
        assert_like_clean(table, clean, except_for=[sensor])


def test_empty_values_only_come_from_dropouts(rows, log):
    expected = (log["fault_type"] == "sensor_dropout").sum()
    assert rows[SENSORS].isna().sum().sum() == expected


def test_stuck_sensor_repeats_the_value_before_it(rows, clean, log, many_faults):
    shortest = many_faults["stuck_sensor"]["flights"]["min"]
    for _, table in delivered(rows, log, "stuck_sensor").groupby("fault_id"):
        sensor, life = table["sensor"].iloc[0], table["engine_lifecycle_id"].iloc[0]
        assert len(table) >= shortest
        assert table[sensor].nunique() == 1
        assert table[sensor].iloc[0] == clean.at[(life, table["cycle"].min() - 1), sensor]
        assert table["cycle"].max() - table["cycle"].min() + 1 == len(table)
        assert_like_clean(table, clean, except_for=[sensor])


def test_stuck_sensor_never_picks_one_that_repeats_naturally(log, inputs):
    quiet = set(inputs.runs.loc[inputs.runs["longest_run"] >= 15, "sensor"])
    assert "sensor_01" in quiet
    assert not quiet & set(log.loc[log["fault_type"] == "stuck_sensor", "sensor"])


def test_unit_drift_converts_one_base_for_one_day(simulation, rows, clean, log):
    hot = [name for name, sensor in load_sensors().items() if sensor.unit == "rankine"]
    table = delivered(rows, log, "unit_drift")
    assert_like_clean(table, clean, except_for=hot)
    original = clean.loc[pd.MultiIndex.from_frame(table[KEYS])]
    for sensor in hot:
        expected = original[sensor].to_numpy() * RANKINE_TO_KELVIN
        assert np.allclose(table[sensor], expected, atol=0.006)
    assert (table.groupby("fault_id")["event_time"].apply(lambda t: t.dt.date.nunique()) == 1).all()


def test_schema_drift_adds_a_column_to_whole_days(rows, clean, log):
    table = delivered(rows, log, "schema_drift")
    assert_like_clean(table, clean)
    with_column = rows["vibration_aux"].notna()
    assert with_column.sum() == len(table)
    # Every regular file of the day has it. A re-sent copy of an older file rightly doesn't.
    regular = ~rows["file"].str.contains("Z_")
    days = rows["arrival"].dt.date
    assert with_column[regular].groupby(days[regular]).nunique().max() == 1


def test_volume_anomaly_rows_never_arrive(rows, log):
    keys = log.loc[log["fault_type"] == "volume_anomaly", KEYS]
    assert len(keys) > 0
    assert rows.merge(keys, on=KEYS).empty


def test_late_arrivals_are_complete_but_late(rows, clean, log):
    table = delivered(rows, log, "late_arrival")
    assert_like_clean(table, clean)
    assert (table["arrival"] - table["event_time"] >= pd.Timedelta(hours=2)).all()


def test_out_of_order_flights_arrive_in_the_wrong_order(rows, clean, log):
    table = delivered(rows, log, "out_of_order")
    assert_like_clean(table, clean)
    for _, pair in table.sort_values("cycle").groupby("fault_id"):
        earlier, later = pair["arrival"]
        assert earlier > later


def test_corrections_hold_the_right_values(simulation, clean, log):
    corrections = simulation.delivery.corrections
    stopping = log[log["fault_type"].isin(["unit_drift", "volume_anomaly"])]
    assert set(corrections) == set(stopping["fault_id"])
    for fault_id, table in corrections.items():
        assert len(table) == (stopping["fault_id"] == fault_id).sum()
        assert_like_clean(table, clean)


def test_delivered_data_does_not_say_what_is_wrong(rows):
    assert set(rows.columns) == {*READING_COLUMNS, "file", "arrival", "vibration_aux"}
    pattern = r"readings/date=\d{4}-\d\d-\d\d/readings_\d{8}T\d{4}Z(_[b-z])?\.json"
    assert all(re.fullmatch(pattern, name) for name in rows["file"].unique())
    # Extra files of one hour are numbered, whatever is in them.
    endings = rows["file"].str.extract(r"Z_([b-z])\.json")[0].dropna()
    assert "b" in set(endings)


def test_first_week_has_no_stopping_problem(simulation, log, config):
    stopping = log[log["fault_type"].isin(["unit_drift", "volume_anomaly"])]
    first = pd.Timestamp(config.start_date) + pd.Timedelta(days=7)
    assert (pd.to_datetime(stopping["event_date"]) >= first).all()


def test_nothing_arrives_after_the_end(rows, config):
    end = pd.Timestamp(config.start_date) + pd.Timedelta(days=config.days)
    assert rows["arrival"].max() <= end


def test_a_clean_run_has_no_problems(inputs, config):
    simulation = run_simulation(inputs, config, 5, "backtest", fixed_interval(35), {})
    rows = simulation.delivery.rows
    assert simulation.delivery.log.empty and not simulation.delivery.corrections
    assert len(rows) == len(simulation.clean)
    assert not rows["file"].str.contains("Z_").any()


def test_problems_do_not_change_what_the_fleet_did(inputs, config, simulation):
    clean = run_simulation(inputs, config, 5, "backtest", fixed_interval(35), {})
    assert clean.world.fingerprint() == simulation.world.fingerprint()
    pd.testing.assert_frame_equal(
        clean.fleet.maintenance_events, simulation.fleet.maintenance_events
    )
    pd.testing.assert_frame_equal(clean.clean, simulation.clean)


@pytest.mark.parametrize("flip", [False, True])
def test_last_of_two_changes_at_one_moment_decides_the_base(flip):
    """An engine swap that ends on the morning of a move. This went wrong once, and it made the
    answer key wrong, not the pipeline."""
    morning = pd.Timestamp("2026-01-15 05:00")
    events = pd.DataFrame(
        {
            "event_id": ["AST-1", "AST-2", "AST-3"],
            "event_time": [pd.Timestamp("2026-01-01"), morning, morning],
            "aircraft_id": "AC-1",
            "base": ["YYZ", "YYZ", "YOW"],
        }
    )
    flights = pd.DataFrame(
        {
            "aircraft_id": "AC-1",
            "event_time": pd.to_datetime(["2026-01-14 09:00", "2026-01-15 09:00"]),
        }
    )
    assert list(base_at_flight(flights, events[::-1] if flip else events)) == ["YYZ", "YOW"]
