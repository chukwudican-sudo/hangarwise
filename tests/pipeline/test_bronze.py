"""Bronze must hold every landed line exactly once, unchanged, with the right arrival time."""

import datetime as dt
import json

import pytest

from pipelines.bronze import ASSET_COLUMNS, MAINTENANCE_COLUMNS, READING_COLUMNS, load_bronze
from pipelines.layout import Layout
from simulator import fleet, readings

START = "2026-01-01"


def reading(life="AC-1-L01", cycle=1, time="2026-01-01T08:10:00Z", **extra):
    row = dict.fromkeys(READING_COLUMNS, 1.0)
    row |= {"aircraft_id": "AC-1", "engine_serial": "ENG-1", "engine_lifecycle_id": life}
    return json.dumps(row | {"cycle": cycle, "event_time": time} | extra)


def put(folder, name, *lines):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


@pytest.fixture
def layout(spark, tmp_path, request):
    """An empty landing folder and an empty bronze schema, new for every test."""
    prefix = f"t{abs(hash(request.node.name)) % 10**8}_"
    result = Layout(None, prefix, str(tmp_path / "landing"), str(tmp_path / "checkpoints"))
    for feed in ("readings", "history", "corrections", "asset_events", "maintenance_events"):
        (tmp_path / "landing" / feed).mkdir(parents=True)
    spark.sql(f"CREATE SCHEMA {result.schema('bronze')}")
    yield result
    spark.sql(f"DROP SCHEMA {result.schema('bronze')} CASCADE")


@pytest.fixture
def landing(tmp_path):
    return tmp_path / "landing"


def bronze(spark, layout, name="bronze_sensor_readings"):
    return spark.table(layout.table("bronze", name)).collect()


def test_column_lists_match_the_simulator():
    """The pipeline keeps its own copy of the contract, so it never has to import the simulator."""
    assert READING_COLUMNS == readings.READING_COLUMNS
    assert ASSET_COLUMNS == fleet.ASSET_COLUMNS
    assert MAINTENANCE_COLUMNS == fleet.MAINTENANCE_COLUMNS


def test_each_file_is_loaded_once(spark, layout, landing):
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", reading(cycle=1))
    load_bronze(spark, layout, START)
    load_bronze(spark, layout, START)
    assert len(bronze(spark, layout)) == 1
    put(landing, "readings/date=2026-01-01/readings_20260101T1000Z.json", reading(cycle=2))
    load_bronze(spark, layout, START)
    assert len(bronze(spark, layout)) == 2


def test_lines_are_kept_unchanged_even_when_delivered_twice(spark, layout, landing):
    line = reading()
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", line)
    put(landing, "readings/date=2026-01-01/readings_20260101T1200Z_b.json", line)
    load_bronze(spark, layout, START)
    assert [row.raw for row in bronze(spark, layout)] == [line, line]


def test_arrival_time_comes_from_the_file_name(spark, layout, landing):
    put(landing, "readings/date=2026-01-05/readings_20260105T1300Z_b.json", reading())
    put(landing, "corrections/date=2026-01-06/corrections_20260106T0600Z.json", reading())
    put(landing, "history/history_YYZ.json", reading(time="2025-12-01T08:00:00Z"))
    load_bronze(spark, layout, START)
    found = {row.feed: (row.arrival_time, str(row.arrival_date)) for row in bronze(spark, layout)}
    assert found == {
        "readings": (dt.datetime(2026, 1, 5, 13), "2026-01-05"),
        "corrections": (dt.datetime(2026, 1, 6, 6), "2026-01-06"),
        "history": (dt.datetime(2026, 1, 1), "2026-01-01"),
    }


def test_midnight_file_belongs_to_the_day_that_just_ended(spark, layout, landing):
    late = reading(time="2026-01-05T23:20:00Z")
    put(landing, "readings/date=2026-01-06/readings_20260106T0000Z.json", late)
    load_bronze(spark, layout, START)
    assert str(bronze(spark, layout)[0].arrival_date) == "2026-01-05"


def test_source_file_is_the_same_on_every_computer(spark, layout, landing):
    name = "readings/date=2026-01-01/readings_20260101T0900Z.json"
    put(landing, name, reading())
    load_bronze(spark, layout, START)
    assert bronze(spark, layout)[0].source_file == name


def test_unexpected_columns_are_rescued(spark, layout, landing):
    name = "readings/date=2026-01-01/readings_20260101T0900Z.json"
    put(landing, name, reading(cycle=1), reading(cycle=2, vibration_aux=1.25))
    load_bronze(spark, layout, START)
    rescued = [row._rescued_data for row in bronze(spark, layout)]
    assert rescued.count(None) == 1
    assert json.loads(next(r for r in rescued if r)) == {"vibration_aux": "1.25"}


def test_unreadable_line_is_kept_whole(spark, layout, landing):
    broken = '{"aircraft_id": "AC-1", "cycle": '
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", broken, reading())
    load_bronze(spark, layout, START)
    rows = bronze(spark, layout)
    assert len(rows) == 2
    bad = next(row for row in rows if row.raw == broken)
    assert bad._rescued_data == broken and bad.event_time is None


def test_daily_event_files_are_loaded(spark, layout, landing):
    event = {"event_id": "MNT-1", "event_time": "2026-01-03T05:00:00Z", "event_type": "failure"}
    put(landing, "maintenance_events/date=2026-01-03/maintenance_events.json", json.dumps(event))
    load_bronze(spark, layout, START)
    rows = bronze(spark, layout, "bronze_maintenance_events")
    assert len(rows) == 1
    assert str(rows[0].arrival_date) == "2026-01-03"
    assert rows[0].event_time == dt.datetime(2026, 1, 3, 5)
    assert "feed" not in rows[0].asDict()


def test_all_feeds_land_in_one_delta_table(spark, layout, landing):
    """Three streams write to this table. None of them may lose rows to the others."""
    put(landing, "readings/date=2026-01-01/readings_20260101T0900Z.json", reading(cycle=1))
    put(landing, "history/history_YYZ.json", reading(cycle=2), reading(cycle=3))
    put(landing, "corrections/date=2026-01-02/corrections_20260102T0600Z.json", reading(cycle=4))
    load_bronze(spark, layout, START)
    table = layout.table("bronze", "bronze_sensor_readings")
    assert spark.sql(f"DESCRIBE DETAIL {table}").first().format == "delta"
    counts = {
        row.feed: row["count"] for row in spark.table(table).groupBy("feed").count().collect()
    }
    assert counts == {"readings": 1, "history": 2, "corrections": 1}
