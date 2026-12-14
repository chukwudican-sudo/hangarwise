"""The refresh benchmark must process the right days, and end with the same tables both ways."""

import shutil

import pytest
from fleet_fixtures import *  # noqa: F403
from healthy_fixtures import *  # noqa: F403

from benchmarks import refresh
from simulator.policies import fixed_interval
from simulator.run import run_simulation, write_simulation


@pytest.fixture(scope="module")
def source(tmp_path_factory, inputs, config):
    folder = tmp_path_factory.mktemp("sim") / "run"
    simulation = run_simulation(inputs, config, 5, "validation", fixed_interval(35), {})
    write_simulation(folder, inputs, simulation, {})
    return folder / "landing"


@pytest.fixture
def make_lake(spark, source, tmp_path, limits, reference):
    def drop():
        for layer in refresh.TABLES:
            spark.sql(f"DROP SCHEMA IF EXISTS bench_{layer} CASCADE")

    def make(name: str) -> refresh.Lake:
        drop()
        return refresh.Lake(spark, source, tmp_path / name, limits, reference)

    yield make
    drop()


def test_day_by_day_and_all_at_once_give_the_same_tables(make_lake):
    steps = refresh.day_by_day(make_lake("slow"), sizes=(4, 8))
    assert [(r["days"], r["day"]) for r in steps["rows"]] == [
        (4, 2), (4, 3), (4, 4), (8, 6), (8, 7), (8, 8),
    ]  # fmt: skip
    assert all(set(r["steps"]) == set(refresh.STEPS) for r in steps["rows"])
    once = refresh.everything(make_lake("fast"), 8)
    assert refresh.differences(steps["checksums"]["8"], once["checksums"]["8"]) == []
    # And the comparison does see a difference when there is one.
    assert "silver.sensor_readings" in refresh.differences(
        steps["checksums"]["4"], steps["checksums"]["8"]
    )


def test_every_file_lands_exactly_once(make_lake, source, config):
    lake = make_lake("files")
    landing = lake.work / "landing"
    lake._land(1, 10)
    first = {p.relative_to(landing) for p in landing.rglob("*.json")}
    shutil.rmtree(landing)
    lake._land(11, config.days + 1)
    second = {p.relative_to(landing) for p in landing.rglob("*.json")}
    assert not first & second
    assert first | second == {p.relative_to(source) for p in source.rglob("*.json")}
    assert any("history" in str(path) for path in first)
