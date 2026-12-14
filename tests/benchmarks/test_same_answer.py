"""A fast program with other results is no benchmark. Both versions must give the same answer."""

import json
from pathlib import Path

import fake_engines
import numpy as np
import pandas as pd
import pytest
from fleet_fixtures import *  # noqa: F403

from benchmarks import in_pandas, in_spark
from benchmarks.fleet import FLIGHTS, make_fleet
from benchmarks.settings import models
from pipelines.bronze import READING_COLUMNS
from pipelines.features import FEATURE_SENSORS, FEATURES
from simulator.landing import deliver_correction
from simulator.run import write_simulation

KEY = ["engine_lifecycle_id", "cycle"]
STUCK_AFTER = 15


@pytest.fixture(scope="module")
def rules(inputs):
    """What both versions get: start, lively sensors, the stuck limit and healthy levels."""
    model = models()
    stats = inputs.stats[inputs.stats["sensor"].isin(FEATURE_SENSORS)]
    levels = [
        (model[r.subset], int(r.regime), r.sensor, float(r.mean), float(r.within_sd))
        for r in stats.itertuples()
    ]
    runs = inputs.runs[inputs.runs["longest_run"] < STUCK_AFTER]
    lively = {(model[r.subset], r.sensor) for r in runs.itertuples()}
    return "2026-01-01", lively, STUCK_AFTER, levels


@pytest.fixture(scope="module")
def problem_fleet(tmp_path_factory, inputs, simulation):
    """A simulated fleet with every kind of problem, corrections, and some lost flights."""
    folder = tmp_path_factory.mktemp("sim") / "run"
    write_simulation(folder, inputs, simulation, {})
    for number, path in enumerate(sorted((folder / "corrections").glob("*.json"))):
        arrival = pd.Timestamp("2026-03-01") + pd.Timedelta(hours=number)
        deliver_correction(folder, folder / "landing", path.stem, arrival)
    # Flights that never arrive. "The last 20 flights" and "the last 20 rows" then differ.
    for path in sorted((folder / "landing" / "readings").rglob("*.json"))[100:110]:
        path.unlink()
    base = simulation.world.aircraft.set_index("aircraft_id")["engine_model"]
    flown = pd.concat([simulation.history, simulation.clean])
    lives = flown[["aircraft_id", "engine_lifecycle_id"]].drop_duplicates()
    lives.assign(engine_model=lives["aircraft_id"].map(base)).drop(
        columns="aircraft_id"
    ).to_parquet(folder / "landing" / "engines.parquet", index=False)
    return folder / "landing"


@pytest.fixture(scope="module")
def long_engines():
    """Made-up engines that live long enough for the benchmark."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fake_engines, "SHORTEST", FLIGHTS + 5)
        patch.setattr(fake_engines, "LONGEST", FLIGHTS + 30)
        return fake_engines.make_engines(units_per_subset=3)


@pytest.fixture(scope="module")
def made_fleet(tmp_path_factory, rules, long_engines):
    """A fleet of the kind the benchmark runs on."""
    folder = tmp_path_factory.mktemp("made") / "fleet"
    make_fleet(folder, long_engines, models(), rules[1], engines=150, seed=3)
    return folder


@pytest.fixture(scope="module", params=["problem_fleet", "made_fleet"])
def both(request, spark, rules, tmp_path_factory):
    """The results of both versions on the same files."""
    folder = request.getfixturevalue(request.param)
    output = tmp_path_factory.mktemp("output")
    in_spark.run(spark, folder, output / "spark", *rules)
    in_pandas.run(folder, output / "pandas", *rules)

    def load(name: str, by: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
        tables = []
        for engine in ("spark", "pandas"):
            table = pd.read_parquet(output / engine / f"{name}.parquet")
            for column in ("event_time", "arrival_time"):
                if column in table:
                    table[column] = pd.to_datetime(table[column], utc=True).astype(
                        "datetime64[us, UTC]"
                    )
            tables.append(table.sort_values(by, ignore_index=True))
        return tables[0], tables[1]

    return load


def test_the_same_readings_are_kept_and_the_same_copies_refused(both):
    spark_version, pandas_version = both("judged", [*KEY, "source_file", "reason", "raw"])
    columns = [*READING_COLUMNS, "arrival_time", "source_file", "reason", "kept_file", "raw"]
    pd.testing.assert_frame_equal(
        spark_version[columns], pandas_version[columns], check_dtype=False, check_exact=True
    )
    assert {"exact_duplicate", "conflicting_duplicate"} <= set(spark_version["reason"].dropna())


def test_the_same_sensor_values_are_flagged(both):
    order = [*KEY, "sensor", "reason"]
    spark_version, pandas_version = both("flags", order)
    assert set(spark_version["reason"]) == {"dropout", "stuck"}
    pd.testing.assert_frame_equal(
        spark_version[order], pandas_version[order], check_dtype=False, check_exact=True
    )


def test_the_features_are_the_same(both):
    spark_version, pandas_version = both("features", KEY)
    same = [*KEY, "engine_model", "regime", "masked_values"]
    pd.testing.assert_frame_equal(spark_version[same], pandas_version[same], check_dtype=False)
    assert (spark_version["masked_values"] > 0).any()
    for name in FEATURES:
        np.testing.assert_allclose(
            spark_version[name], pandas_version[name], atol=2e-6, rtol=1e-9, err_msg=name
        )


def test_the_correction_is_part_of_the_comparison(problem_fleet):
    """Otherwise the first test could pass without ever looking at that rule."""
    assert list(problem_fleet.glob("corrections/**/*.json"))


def test_a_fleet_has_the_promised_size_and_problems(made_fleet, rules):
    details = json.loads((made_fleet / "fleet.json").read_text())
    files = sorted((made_fleet / "readings").glob("*.json"))
    lines = [json.loads(line) for path in files for line in path.read_text().splitlines()]
    assert details["engines"] == 150 and details["readings"] == 150 * FLIGHTS
    assert len(lines) == details["readings"] + details["sent_twice"]
    assert details["bytes"] == sum(path.stat().st_size for path in files)
    assert len({line["engine_lifecycle_id"] for line in lines}) == 150
    assert set(lines[0]) == set(READING_COLUMNS)


def test_a_fleet_is_the_same_every_time(made_fleet, rules, long_engines, tmp_path):
    make_fleet(tmp_path / "fleet", long_engines, models(), rules[1], engines=150, seed=3)
    for path in sorted(Path(made_fleet).rglob("*.json")):
        assert (tmp_path / "fleet" / path.relative_to(made_fleet)).read_bytes() == path.read_bytes()


def test_engines_that_are_too_short_are_refused(tmp_path, engines, rules):
    with pytest.raises(ValueError, match="at least 100 flights"):
        make_fleet(tmp_path / "fleet", engines, models(), rules[1], engines=10)
