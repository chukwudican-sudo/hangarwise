"""Gold must be complete, joinable and repeatable, and a frozen decision must stay frozen."""

import datetime as dt
import shutil
from pathlib import Path

import pandas as pd
import pytest
from test_silver_readings import days, silver, table_hash

from pipelines.bronze import load_bronze
from pipelines.daily import update_silver
from pipelines.features import FEATURES, make_features
from pipelines.gold import touched_lives, update_gold
from pipelines.silver_assets import with_model
from pipelines.snapshots import take_snapshot
from quality.checks import create_tables, update_flags
from simulator.faults import base_at_flight

KEY = ["engine_lifecycle_id", "cycle"]
TABLES = {
    "engine_features": KEY,
    "fact_engine_cycle": KEY,
    "fact_maintenance_event": ["event_id"],
    "fact_aircraft_day": ["aircraft_id", "date_key"],
    "fact_dq_check": ["date_key", "check_name", "scope"],
    "dim_engine": ["engine_key"],
    "dim_base": ["base_key"],
    "dim_date": ["date_key"],
}


def gold(spark, layout, name):
    return spark.table(layout.table("gold", name)).toPandas()


def hashes(spark, layout, names=tuple(TABLES)):
    return {name: table_hash(gold(spark, layout, name).astype(str)) for name in names}


@pytest.fixture(scope="module")
def golden(spark, lake, limits, reference, period, config):
    """The shared fleet with gold on top, and three frozen days."""
    update_gold(spark, lake, reference, period.start, period.days, *days(config))
    for day in (days(config)[3], days(config)[6], days(config)[9]):
        assert take_snapshot(spark, lake, reference, limits, day)
    return lake


@pytest.mark.parametrize("name", TABLES)
def test_grain_is_what_the_contract_says(spark, golden, name):
    table = gold(spark, golden, name)
    assert len(table) > 0
    assert not table.duplicated(TABLES[name]).any()
    assert table[TABLES[name]].notna().all().all()


def test_every_fact_finds_its_dimensions(spark, golden):
    keys = {
        "engine_key": set(gold(spark, golden, "dim_engine")["engine_key"]),
        "base_key": set(gold(spark, golden, "dim_base")["base_key"]),
        "date_key": set(gold(spark, golden, "dim_date")["date_key"]),
    }
    for name in TABLES:
        if name.startswith("fact_"):
            table = gold(spark, golden, name)
            for key in set(table.columns) & set(keys):
                values = table[key]
                if name == "fact_dq_check" and key == "base_key":
                    values = values.dropna()
                assert set(values) <= keys[key], f"{name}.{key}"


def test_every_flight_is_in_gold_once(spark, golden):
    flights = silver(spark, golden)[KEY].sort_values(KEY, ignore_index=True)
    for name in ("engine_features", "fact_engine_cycle"):
        table = gold(spark, golden, name)[KEY].sort_values(KEY, ignore_index=True)
        pd.testing.assert_frame_equal(table, flights)


def test_flights_point_to_the_base_the_aircraft_was_at(spark, golden, simulation):
    base = base_at_flight(simulation.clean, simulation.fleet.asset_events)
    truth = simulation.clean[KEY].assign(true_base=base)
    both = gold(spark, golden, "fact_engine_cycle").merge(truth, on=KEY)
    assert len(both) > 500
    assert (both["base_key"] == both["true_base"]).all()


def test_aircraft_days_match_the_simulator(spark, golden, simulation, world, config):
    """Availability is a headline number, so check it against the simulator's own count."""
    table = gold(spark, golden, "fact_aircraft_day")
    assert len(table) == len(world.aircraft) * config.days
    counted = table[table["status"] == "available"].groupby(["date_key", "base_key"]).size()
    daily = simulation.fleet.daily
    for row in daily.itertuples():
        key = int((config.start_date + dt.timedelta(days=row.day)).strftime("%Y%m%d"))
        # The simulator counts in the morning. An engine can still fail between then and noon.
        found = counted.get((key, row.base), 0)
        assert row.available - 2 <= found <= row.available
    assert abs(counted.sum() - daily["available"].sum()) <= 0.02 * daily["available"].sum()


def test_headline_numbers_match_the_events(spark, golden, simulation, config):
    (row,) = spark.table(golden.table("gold", "kpi_headline")).toPandas().itertuples()
    events = simulation.fleet.maintenance_events
    planned = (events["event_type"] == "swap_started") & (events["reason"] == "planned")
    assert row.failures == (events["event_type"] == "failure").sum()
    assert row.planned_swaps == planned.sum()
    delivered = simulation.delivery.rows.drop_duplicates(KEY)
    assert row.flights == len(delivered)
    assert 50 < row.availability_pct <= 100
    assert 0 < row.late_pct < 50


def test_an_event_is_handled_on_the_day_it_arrives(spark, golden, simulation, config):
    """An engine that comes off in the morning doesn't fly that day. Its swap still has to count.

    Production loads one day at a time. Most tests here load all days at once, which hides this.
    """
    events, quiet = simulation.fleet.maintenance_events, 0
    day_of = pd.to_datetime(events["event_time"]).dt.date.astype(str)
    flown = simulation.clean.assign(day=simulation.clean["event_time"].dt.date.astype(str))
    for day in days(config):
        touched = set(touched_lives(spark, golden, day).toPandas()["engine_lifecycle_id"])
        mine = set(events.loc[day_of == day, "engine_lifecycle_id"])
        assert mine <= touched, day
        quiet += len(mine - set(flown.loc[flown["day"] == day, "engine_lifecycle_id"]))
    assert quiet > 5


def test_every_view_can_be_read(spark, golden):
    for path in Path("sql").glob("*.sql"):
        assert spark.table(golden.table("gold", path.stem)).count() > 0, path.stem


def test_rerunning_a_date_changes_nothing(spark, golden, reference, period, config):
    before = hashes(spark, golden)
    for day in (days(config)[2], days(config)[8]):
        update_gold(spark, golden, reference, period.start, period.days, day)
    assert hashes(spark, golden) == before


def test_a_frozen_day_is_never_written_again(spark, golden, limits, reference, config):
    before = hashes(spark, golden, ("decision_snapshot",))
    assert not take_snapshot(spark, golden, reference, limits, days(config)[6])
    assert hashes(spark, golden, ("decision_snapshot",)) == before


def test_snapshot_holds_every_installed_engine_once(spark, golden, world):
    table = gold(spark, golden, "decision_snapshot")
    assert not table.duplicated(["snapshot_date", "engine_lifecycle_id"]).any()
    assert not table.duplicated(["snapshot_date", "aircraft_id"]).any()
    assert set(table["status"]) <= {"flying", "failed"}
    assert (table.groupby("snapshot_date").size() <= len(world.aircraft)).all()
    flown = table[table["last_cycle"] > 0]
    assert flown["sensor_09_z"].notna().mean() > 0.95
    assert flown["flights_per_day"].between(1, 3).all()


def test_snapshot_only_knows_what_had_arrived(spark, golden):
    readings = silver(spark, golden)
    for row in gold(spark, golden, "decision_snapshot").itertuples():
        end = pd.Timestamp(row.snapshot_date) + pd.Timedelta(days=1)
        mine = readings[readings["engine_lifecycle_id"] == row.engine_lifecycle_id]
        arrived = mine.loc[mine["arrival_time"] <= end, "cycle"]
        assert row.last_cycle == (arrived.max() if len(arrived) else 0)


def test_late_data_changes_today_but_never_a_past_decision(
    spark, golden, make_layout, limits, reference, period, config
):
    """Hold back one day of files, freeze a decision, then let the files arrive after all."""
    layout = make_layout()
    landing = Path(layout.landing)
    shutil.copytree(golden.landing, landing, dirs_exist_ok=True)
    held_back = landing.parent / "held_back"
    late_day, decision_day = days(config)[4], days(config)[5]
    shutil.move(landing / "readings" / f"date={late_day}", held_back)
    upto = days(config)[:6]
    load_bronze(spark, layout, period.start)
    update_silver(spark, layout, *upto)
    create_tables(spark, layout)
    update_flags(spark, layout, limits, *upto)
    update_gold(spark, layout, reference, period.start, period.days, *upto)
    take_snapshot(spark, layout, reference, limits, decision_day)
    frozen = hashes(spark, layout, ("decision_snapshot",))
    features = gold(spark, layout, "engine_features")

    # The files turn up now. Their names still say when they should have arrived, so give them the
    # names of a later day, the way a real late delivery would look.
    for path in sorted(held_back.glob("*.json")):
        name = path.name.replace(late_day.replace("-", ""), days(config)[6].replace("-", ""))
        goal = landing / "readings" / f"date={days(config)[6]}" / name.replace("Z", "Z_x")
        shutil.copyfile(path, goal)
    load_bronze(spark, layout, period.start)
    update_silver(spark, layout, days(config)[6])
    update_flags(spark, layout, limits, days(config)[6])
    update_gold(spark, layout, reference, period.start, period.days, days(config)[6])
    assert not take_snapshot(spark, layout, reference, limits, decision_day)

    assert hashes(spark, layout, ("decision_snapshot",)) == frozen
    both = features.merge(gold(spark, layout, "engine_features"), on=KEY, suffixes=("", "_new"))
    after_gap = both[both["event_time"] > pd.Timestamp(late_day) + pd.Timedelta(days=1)]
    moved = (after_gap["sensor_09_mean_20"] != after_gap["sensor_09_mean_20_new"]).mean()
    assert moved > 0.8


def test_features_equal_a_rebuild_in_one_go(spark, golden, reference):
    """However the rows came in, the table must equal features made once from final silver."""
    readings = with_model(spark, golden, spark.table(golden.table("silver", "sensor_readings")))
    flags = spark.table(golden.table("silver", "sensor_flags"))
    assert flags.count() > 0
    rebuilt = make_features(readings, flags, list(reference.levels), []).toPandas()
    table = gold(spark, golden, "engine_features")
    columns = [*KEY, *FEATURES, "masked_values"]
    pd.testing.assert_frame_equal(
        table[columns].sort_values(KEY, ignore_index=True),
        rebuilt[columns].sort_values(KEY, ignore_index=True),
    )
