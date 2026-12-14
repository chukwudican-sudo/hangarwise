"""The Type 2 table must tell, for any moment, which engine was on which aircraft at which base."""

import json

import pandas as pd
import pytest
from test_bronze import START, put
from test_silver_readings import days, silver, simulated, table_hash  # noqa: F401

from pipelines.bronze import ASSET_COLUMNS, load_feed
from pipelines.silver_assets import update_assets, update_maintenance, with_assets


def event(number, time, **state):
    row = dict.fromkeys(ASSET_COLUMNS) | {"aircraft_id": "AC-1", "base": "YYZ"}
    return json.dumps(row | {"event_id": f"AST-{number}", "event_time": time} | state)


def run(spark, layout, *dates):
    load_feed(spark, layout, "asset_events", "bronze_asset_events", ASSET_COLUMNS, START)
    for date in dates:
        update_assets(spark, layout, date)


def history(spark, layout):
    return silver(spark, layout, "assets").sort_values("valid_from", ignore_index=True)


def test_a_change_closes_the_old_row_and_opens_a_new_one(spark, layout, landing):
    put(landing, "asset_events/date=2026-01-01/asset_events.json", event(1, "2025-12-01T05:00:00Z"))
    run(spark, layout, "2026-01-01")
    put(
        landing,
        "asset_events/date=2026-01-09/asset_events.json",
        event(2, "2026-01-09T05:00:00Z", base="YOW"),
    )
    run(spark, layout, "2026-01-09")
    table = history(spark, layout)
    assert table["base"].tolist() == ["YYZ", "YOW"]
    assert table["is_current"].tolist() == [False, True]
    assert table["valid_to"][0] == table["valid_from"][1] == pd.Timestamp("2026-01-09 05:00")


def test_an_event_that_arrives_late_is_put_in_the_middle(spark, layout, landing):
    put(landing, "asset_events/date=2026-01-01/asset_events.json", event(1, "2025-12-01T05:00:00Z"))
    put(
        landing,
        "asset_events/date=2026-01-09/asset_events.json",
        event(3, "2026-01-09T05:00:00Z", base="YVR"),
    )
    run(spark, layout, "2026-01-01", "2026-01-09")
    put(
        landing,
        "asset_events/date=2026-01-10/asset_events.json",
        event(2, "2026-01-05T05:00:00Z", base="YOW"),
    )
    run(spark, layout, "2026-01-10")
    table = history(spark, layout)
    assert table["base"].tolist() == ["YYZ", "YOW", "YVR"]
    assert table["valid_to"].tolist()[:2] == table["valid_from"].tolist()[1:]
    assert table["is_current"].tolist() == [False, False, True]


def test_two_changes_at_one_moment_leave_one_row(spark, layout, landing):
    put(
        landing,
        "asset_events/date=2026-01-01/asset_events.json",
        event(1, "2026-01-01T05:00:00Z", engine_serial="ENG-1"),
        event(2, "2026-01-01T05:00:00Z", engine_serial="ENG-1", base="YOW"),
    )
    run(spark, layout, "2026-01-01")
    assert history(spark, layout)["base"].tolist() == ["YOW"]


@pytest.fixture(scope="module")
def assets(spark, simulated, config):  # noqa: F811
    for day in days(config):
        update_assets(spark, simulated, day)
        update_maintenance(spark, simulated, day)
    return simulated


def test_periods_have_no_overlap_and_no_gap(spark, assets, world):
    table = silver(spark, assets, "assets").sort_values(["aircraft_id", "valid_from"])
    for _, one in table.groupby("aircraft_id"):
        assert one["valid_to"].tolist()[:-1] == one["valid_from"].tolist()[1:]
        assert one["is_current"].tolist() == [False] * (len(one) - 1) + [True]
    assert table["aircraft_id"].nunique() == len(world.aircraft)


def test_every_flight_joins_to_the_engine_that_really_flew(spark, assets):
    """The as-of join against the readings themselves: they carry the true engine of each flight."""
    readings = spark.table(assets.table("silver", "sensor_readings")).withColumnRenamed(
        "engine_lifecycle_id", "flown_lifecycle_id"
    )
    joined = with_assets(
        readings, spark.table(assets.table("silver", "assets")), ["engine_lifecycle_id", "base"]
    ).toPandas()
    assert len(joined) == readings.count()
    assert (joined["flown_lifecycle_id"] == joined["engine_lifecycle_id"]).all()
    assert joined["base"].notna().all()


def test_base_follows_relocations(spark, assets, simulation, world):
    moved = simulation.fleet.asset_events.query("change == 'relocated'")
    assert len(moved) > 0
    table = silver(spark, assets, "assets")
    for row in moved.itertuples():
        mine = table[table["aircraft_id"] == row.aircraft_id]
        assert row.base in set(mine["base"]) and mine["base"].nunique() > 1


def test_rerun_changes_nothing(spark, assets, config):  # noqa: F811
    names = ("assets", "maintenance_events")
    before = [table_hash(silver(spark, assets, name).astype(str)) for name in names]
    for day in (days(config)[0], days(config)[5]):
        update_assets(spark, assets, day)
        update_maintenance(spark, assets, day)
    assert before == [table_hash(silver(spark, assets, name).astype(str)) for name in names]


def test_every_maintenance_event_is_there_once(spark, assets, simulation):
    table = silver(spark, assets, "maintenance_events")
    assert table["event_id"].is_unique
    assert set(table["event_id"]) == set(simulation.fleet.maintenance_events["event_id"])
