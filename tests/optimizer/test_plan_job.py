"""The Databricks planning job, on small local tables."""

import datetime as dt
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from gold_tables import events_until, snapshot_of

from optimizer.jobs import plan as job
from optimizer.jobs.plan import create_tables, plan_day
from optimizer.jobs.plan import events_until as read_events
from pipelines.layout import Layout
from pipelines.tables import to_pandas
from simulator.policies import fixed_interval, simulate

LAYOUT = Layout(catalog=None, prefix="plan_", landing="", checkpoints="")
LAST = 21


@pytest.fixture(scope="module")
def result(world):
    return simulate(world, fixed_interval(45))


@pytest.fixture(scope="module")
def days(config):
    return [config.start_date + dt.timedelta(days=n) for n in range(LAST + 1)]


@pytest.fixture
def gold(spark, world, result, days, monkeypatch):
    """Gold tables as they are after the evening of day 21, with made-up predictions."""
    monkeypatch.setattr(job, "load_config", lambda: world.config)
    monkeypatch.setattr(job, "weights_for", lambda scenario_key: {"effort": 0.3})
    spark.sql(f"DROP DATABASE IF EXISTS {LAYOUT.schema('gold')} CASCADE")
    spark.sql(f"CREATE DATABASE {LAYOUT.schema('gold')}")
    rng, snapshots, predictions = np.random.default_rng(3), [], []
    for number in (20, 21):
        table = snapshot_of(world, result, number).assign(
            snapshot_date=days[number], flights_per_day=2.0
        )
        table["engine_lifecycle_id"] = table["aircraft_id"] + "-now"
        snapshots.append(table)
        flying = table[table["status"] == "flying"]
        p10 = rng.uniform(0, 80, len(flying))
        predictions.append(
            pd.DataFrame(
                {
                    "date_key": job.key_of(days[number]),
                    "engine_lifecycle_id": flying["engine_lifecycle_id"],
                    "engine_key": "KEY-" + flying["aircraft_id"],
                    "model_version": 1,
                    "last_cycle": flying["last_cycle"],
                    "rul_p10": p10,
                    "rul_p50": p10 + 15,
                    "rul_p90": p10 + 40,
                }
            )
        )
    # Everything that ever happens, also later. The job has to leave out what isn't known yet.
    events = result.maintenance_events.rename(columns={"base": "base_key"})
    events["engine_key"] = "KEY-" + events["aircraft_id"]
    events["event_time"] = pd.to_datetime(events["event_time"])
    engines = world.aircraft[["aircraft_id"]].assign(
        engine_key="KEY-" + world.aircraft["aircraft_id"]
    )
    for name, table in {
        "decision_snapshot": pd.concat(snapshots),
        "fact_rul_prediction": pd.concat(predictions),
        "fact_maintenance_event": events[
            ["event_time", "event_type", "reason", "engine_key", "base_key"]
        ],
        "dim_engine": engines,
    }.items():
        spark.createDataFrame(table).write.format("delta").saveAsTable(LAYOUT.table("gold", name))
    create_tables(spark, LAYOUT)

    def read(name):
        table = spark.table(LAYOUT.table("gold", name)).toPandas()
        return table.sort_values(list(table.columns[:3]), ignore_index=True)

    return read


def test_job_plans_every_scenario_once(spark, gold, days, world):
    assert "swaps planned" in plan_day(spark, LAYOUT, days[20])
    plans, status = gold("fact_maintenance_plan"), gold("fact_plan_status")
    assert len(status) == 15 * len(world.config.bases)
    assert not plans.duplicated(["date_key", "scenario_key", "aircraft_id"]).any()
    default = plans[plans["scenario_key"] == "c3-s10"]
    assert len(default) > 5 and (default["start_date"] > days[20]).all()
    planned = plans.groupby(["scenario_key", "base_key"]).size()
    told = status.set_index(["scenario_key", "base_key"])["swaps"]
    assert (planned == told[planned.index]).all() and told.sum() == len(plans)

    view = spark.table(LAYOUT.table("gold", "kpi_plan_daily")).toPandas()
    assert len(view) == len(status) and view["swaps"].sum() == len(plans)
    assert view["expected_cost"].sum() == pytest.approx(plans["cost"].sum(), abs=1)
    week = (
        pd.to_datetime(plans["start_date"]) <= pd.Timestamp(days[20]) + pd.Timedelta(days=7)
    ).sum()
    assert view["swaps_7_days"].sum() == week > 0

    limits = gold("fact_plan_capacity")
    assert len(limits) == 30 * len(status)
    assert (limits["busy"] + limits["planned"] <= limits["room"]).all()

    # Running it again must not change a single value, not even the solving time.
    assert "already planned" in plan_day(spark, LAYOUT, days[20])
    pd.testing.assert_frame_equal(plans, gold("fact_maintenance_plan"))
    pd.testing.assert_frame_equal(status, gold("fact_plan_status"))


def test_a_half_finished_day_is_made_again(spark, gold, days):
    plan_day(spark, LAYOUT, days[20])
    good = gold("fact_maintenance_plan")
    table = LAYOUT.table("gold", "fact_maintenance_plan")
    spark.sql(f"DELETE FROM {LAYOUT.table('gold', 'fact_plan_status')}")
    spark.sql(f"UPDATE {table} SET cost = -1 WHERE scenario_key = 'c1-s5'")
    spark.sql(f"DELETE FROM {table} WHERE scenario_key = 'c5-s20'")
    plan_day(spark, LAYOUT, days[20])
    pd.testing.assert_frame_equal(good, gold("fact_maintenance_plan"))


def test_the_next_day_leaves_the_first_alone(spark, gold, days):
    plan_day(spark, LAYOUT, days[20])
    first = gold("fact_maintenance_plan")
    plan_day(spark, LAYOUT, days[21])
    both = gold("fact_maintenance_plan")
    key = job.key_of(days[20])
    assert both["date_key"].nunique() == 2
    pd.testing.assert_frame_equal(first, both[both["date_key"] == key].reset_index(drop=True))


def test_later_predictions_and_events_change_nothing(spark, gold, days, world, result):
    plan_day(spark, LAYOUT, days[20])
    first = gold("fact_maintenance_plan")
    for name in ("fact_maintenance_plan", "fact_plan_status"):
        spark.sql(f"DELETE FROM {LAYOUT.table('gold', name)}")
    # A newer model predicts the same evening again, much more gloomily.
    predictions = LAYOUT.table("gold", "fact_rul_prediction")
    spark.sql(
        f"INSERT INTO {predictions} SELECT date_key, engine_lifecycle_id, engine_key, 2,"
        f" last_cycle, 0.0, 1.0, 2.0 FROM {predictions}"
    )
    plan_day(spark, LAYOUT, days[20])
    pd.testing.assert_frame_equal(first, gold("fact_maintenance_plan"))
    known = read_events(spark, LAYOUT, days[20]).toPandas()
    assert len(known) == len(events_until(world, result, 20)) < len(result.maintenance_events)


def test_a_day_without_predictions_is_an_error(spark, gold, days):
    with pytest.raises(RuntimeError, match="hasn't been frozen and predicted"):
        plan_day(spark, LAYOUT, days[19])
    assert gold("fact_plan_status").empty


def test_query_statistics_never_reach_the_planner():
    """They made planning on Databricks a hundred times slower. Local Spark doesn't add them."""
    table = pd.DataFrame({"a": [1]})
    table.attrs["metrics"] = ["something big"]
    assert to_pandas(SimpleNamespace(toPandas=lambda: table)).attrs == {}


def test_job_files_do_not_ask_where_they_are():
    """Databricks runs a job file without __file__. Here it always exists, so check the text."""
    files = [path for path in Path(".").glob("*/jobs/*.py") if path.name != "__init__.py"]
    assert len(files) >= 4
    for path in files:
        assert "__file__" not in path.read_text(), path
