"""Silver must hold the right version of every reading, however and whenever it arrived."""

import datetime as dt
import shutil
from pathlib import Path

import pandas as pd
import pytest
from test_bronze import START, put, reading

from pipelines.bronze import READING_COLUMNS, load_bronze, load_feed
from pipelines.silver_readings import update_readings
from simulator.run import write_simulation

KEY = ["engine_lifecycle_id", "cycle"]


def silver(spark, layout, name="sensor_readings"):
    return spark.table(layout.table("silver", name)).toPandas()


def table_hash(table: pd.DataFrame) -> int:
    ordered = table.sort_values(list(table.columns), ignore_index=True)
    return int(pd.util.hash_pandas_object(ordered, index=False).sum())


def days(config):
    return [str(config.start_date + dt.timedelta(days=n)) for n in range(config.days)]


# --- Small cases, one rule each ---------------------------------------------------------------


def run(spark, layout, *dates):
    for feed in ("readings", "corrections"):
        load_feed(spark, layout, feed, "bronze_sensor_readings", READING_COLUMNS, START)
    for date in dates:
        update_readings(spark, layout, date)


def test_exact_copy_is_dropped_and_recorded(spark, layout, landing):
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", reading())
    put(landing, "readings/date=2026-01-01/readings_20260101T1200Z_b.json", reading())
    run(spark, layout, "2026-01-01")
    assert len(silver(spark, layout)) == 1
    (row,) = silver(spark, layout, "quarantine").itertuples()
    assert row.reason == "exact_duplicate"
    assert row.source_file.endswith("1200Z_b.json") and row.kept_file.endswith("0900Z.json")


def test_earliest_arrival_wins_a_conflict_even_if_it_is_loaded_later(spark, layout, landing):
    put(landing, "readings/date=2026-01-02/readings_20260102T0900Z.json", reading(sensor_02=2.0))
    run(spark, layout, "2026-01-02")
    assert silver(spark, layout)["sensor_02"].tolist() == [2.0]
    # The earlier file was stuck somewhere and only turns up now.
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", reading(sensor_02=1.0))
    run(spark, layout, "2026-01-01")
    assert silver(spark, layout)["sensor_02"].tolist() == [1.0]
    (row,) = silver(spark, layout, "quarantine").itertuples()
    assert row.reason == "conflicting_duplicate" and "20260102" in row.source_file


def test_file_name_breaks_a_tie(spark, layout, landing):
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z_b.json", reading(sensor_02=2.0))
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", reading(sensor_02=1.0))
    run(spark, layout, "2026-01-01")
    assert silver(spark, layout)["sensor_02"].tolist() == [1.0]


def test_a_correction_beats_the_earlier_wrong_value(spark, layout, landing):
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", reading(sensor_02=360.0))
    run(spark, layout, "2026-01-01")
    put(
        landing,
        "corrections/date=2026-01-02/corrections_20260102T0600Z.json",
        reading(sensor_02=648.0),
    )
    run(spark, layout, "2026-01-02")
    (row,) = silver(spark, layout).itertuples()
    assert row.sensor_02 == 648.0 and row.corrected
    assert row.first_arrival_time == pd.Timestamp("2026-01-01 09:00")
    (bad,) = silver(spark, layout, "quarantine").itertuples()
    assert bad.reason == "replaced_by_correction"


def test_empty_value_stays_empty(spark, layout, landing):
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", reading(sensor_02=None))
    run(spark, layout, "2026-01-01")
    assert silver(spark, layout)["sensor_02"].isna().all()


@pytest.mark.parametrize("line", ['{"cycle": ', reading(life=None), reading(time="yesterday")])
def test_unusable_line_is_quarantined_not_lost(spark, layout, landing, line):
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", line, reading())
    run(spark, layout, "2026-01-01")
    assert len(silver(spark, layout)) == 1
    (row,) = silver(spark, layout, "quarantine").itertuples()
    assert row.reason == "unreadable" and row.raw == line


# --- The whole simulated fleet, compared with what the simulator knows is right ---------------


@pytest.fixture(scope="module")
def simulated(spark, make_layout, tmp_path_factory, inputs, simulation, config):
    """Fourteen simulated days with every kind of problem, loaded day by day."""
    folder = tmp_path_factory.mktemp("sim") / "run"
    write_simulation(folder, inputs, simulation, {})
    layout = make_layout()
    shutil.copytree(folder / "landing", layout.landing, dirs_exist_ok=True)
    load_bronze(spark, layout, str(config.start_date))
    for day in days(config):
        update_readings(spark, layout, day)
    return layout


def test_silver_has_every_delivered_reading_once(spark, simulated, simulation):
    table = silver(spark, simulated)
    assert not table.duplicated(KEY).any()
    log = simulation.delivery.log
    lost = log.loc[log["fault_type"] == "volume_anomaly", KEY]
    expected = pd.concat([simulation.history, simulation.clean])[KEY].merge(
        lost, on=KEY, how="left", indicator=True
    )
    expected = expected[expected["_merge"] == "left_only"][KEY]
    assert set(table[KEY].itertuples(index=False, name=None)) == set(
        expected.itertuples(index=False, name=None)
    )


def test_silver_equals_the_clean_data_wherever_values_were_not_damaged(
    spark, simulated, simulation
):
    """Covers duplicates, conflicts, late and out-of-order rows, and unannounced columns too."""
    log = simulation.delivery.log
    damaged = log[log["fault_type"].isin(["stuck_sensor", "sensor_dropout", "unit_drift"])]
    clean = pd.concat([simulation.history, simulation.clean])
    both = silver(spark, simulated).merge(clean, on=KEY, suffixes=("", "_clean"))
    both = both.merge(damaged[KEY], on=KEY, how="left", indicator=True)
    both = both[both["_merge"] == "left_only"]
    assert len(both) > 1000
    for name in READING_COLUMNS:
        if name not in KEY:
            assert (both[name] == both[f"{name}_clean"]).all(), name


def test_every_bronze_row_is_accounted_for(spark, simulated):
    """Nothing disappears quietly: rows in = rows kept + rows in quarantine."""
    landed = spark.table(simulated.table("bronze", "bronze_sensor_readings")).count()
    kept, unused = silver(spark, simulated), silver(spark, simulated, "quarantine")
    assert landed == len(kept) + len(unused)


def test_quarantine_holds_exactly_the_injected_duplicates(spark, simulated, simulation):
    """Nothing legitimate is quarantined, and no duplicate is missed."""
    unused = silver(spark, simulated, "quarantine")
    log = simulation.delivery.log
    for reason, fault in (
        ("exact_duplicate", "duplicate_file"),
        ("conflicting_duplicate", "conflicting_duplicate"),
    ):
        found = unused.loc[unused["reason"] == reason, KEY]
        injected = log.loc[log["fault_type"] == fault, KEY]
        assert len(injected) > 0
        assert set(found.itertuples(index=False, name=None)) == set(
            injected.itertuples(index=False, name=None)
        )
    assert set(unused["reason"]) == {"exact_duplicate", "conflicting_duplicate"}


def test_rerunning_any_date_changes_nothing(spark, simulated, config):
    before = [table_hash(silver(spark, simulated, n)) for n in ("sensor_readings", "quarantine")]
    for day in (days(config)[0], days(config)[7], days(config)[-1]):
        update_readings(spark, simulated, day)
    after = [table_hash(silver(spark, simulated, n)) for n in ("sensor_readings", "quarantine")]
    assert before == after


def test_order_of_the_dates_does_not_matter(spark, simulated, make_layout, config):
    """Backwards, the result must be the same as day by day."""
    other = make_layout()
    shutil.copytree(Path(simulated.landing), other.landing, dirs_exist_ok=True)
    load_bronze(spark, other, str(config.start_date))
    for day in reversed(days(config)):
        update_readings(spark, other, day)
    for name in ("sensor_readings", "quarantine"):
        assert table_hash(silver(spark, other, name)) == table_hash(silver(spark, simulated, name))
