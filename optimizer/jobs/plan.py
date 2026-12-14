"""Databricks job: tonight's maintenance plan for one or more days, in every what-if scenario.

Runs as the pipeline login, which can't read the labels or the truth. It uses only what was known on
that evening. A day that already has its plans is left alone, so running it again changes nothing.
"""

import argparse
import datetime as dt
import sys
from pathlib import Path

# The job starts as a single file, so tell Python where the project's packages are.
sys.path.insert(0, str(Path(sys.argv[0]).resolve().parents[2]))

import pandas as pd  # noqa: E402
from pyspark.sql import DataFrame, SparkSession  # noqa: E402
from pyspark.sql import functions as F  # noqa: E402

from optimizer.costs import load_costs  # noqa: E402
from optimizer.scenario import scenario_table, scenarios  # noqa: E402
from optimizer.settings import weights_for  # noqa: E402
from optimizer.situation import PlannerSettings  # noqa: E402
from optimizer.tonight import (  # noqa: E402
    CAPACITY_SCHEMA,
    PLAN_SCHEMA,
    STATUS_SCHEMA,
    plan_tonight,
    tomorrow_morning,
)
from pipelines.gold import SQL  # noqa: E402
from pipelines.layout import Layout, databricks_layout  # noqa: E402
from pipelines.tables import to_pandas  # noqa: E402
from simulator.config import load_config  # noqa: E402


def key_of(date: dt.date) -> int:
    return int(date.strftime("%Y%m%d"))


def create_tables(spark: SparkSession, layout: Layout) -> None:
    for name, schema in (
        ("fact_maintenance_plan", PLAN_SCHEMA),
        ("fact_plan_status", STATUS_SCHEMA),
        ("fact_plan_capacity", CAPACITY_SCHEMA),
    ):
        spark.sql(
            f"CREATE TABLE IF NOT EXISTS {layout.table('gold', name)} ({schema}) USING DELTA"
            " CLUSTER BY (date_key, scenario_key)"
        )
    wanted = spark.createDataFrame(scenario_table(load_config()))
    wanted = wanted.withColumns(
        {name: F.col(name).cast("int") for name in ("crews_per_base", "shop_days")}
    )
    wanted.write.format("delta").mode("overwrite").saveAsTable(layout.table("gold", "dim_scenario"))
    view = SQL / "plan" / "kpi_plan_daily.sql"
    spark.sql(view.read_text().replace("{gold}", layout.schema("gold")))


def events_until(spark: SparkSession, layout: Layout, date: dt.date) -> DataFrame:
    engines = spark.table(layout.table("gold", "dim_engine")).select("engine_key", "aircraft_id")
    evening = F.lit(str(date + dt.timedelta(days=1))).cast("timestamp")
    return (
        spark.table(layout.table("gold", "fact_maintenance_event"))
        .where(F.col("event_time") < evening)
        .join(engines, "engine_key")
        .select(
            "event_time", "event_type", "reason", "aircraft_id", F.col("base_key").alias("base")
        )
    )


def predictions_of(spark: SparkSession, layout: Layout, date: dt.date) -> DataFrame:
    """That evening's predictions, by aircraft. Engines that have never flown are left out."""
    made = spark.table(layout.table("gold", "fact_rul_prediction")).where(
        (F.col("date_key") == key_of(date)) & (F.col("last_cycle") > 0)
    )
    # A day can be predicted again later by a newer model. Only the first was there that evening.
    first = made.agg(F.min("model_version").alias("model_version"))
    frozen = (
        spark.table(layout.table("gold", "decision_snapshot"))
        .where(F.col("snapshot_date") == F.lit(str(date)).cast("date"))
        .select("engine_lifecycle_id", "aircraft_id", "flights_per_day")
    )
    return (
        made.join(first, "model_version")
        .join(frozen, "engine_lifecycle_id")
        .select(
            "aircraft_id",
            "engine_key",
            F.col("rul_p10").alias("p10"),
            F.col("rul_p50").alias("p50"),
            F.col("rul_p90").alias("p90"),
            "flights_per_day",
        )
    )


def plan_day(spark: SparkSession, layout: Layout, date: dt.date) -> str:
    """All scenarios for one evening. Returns one line about what was done."""
    plans, status = (
        layout.table("gold", "fact_maintenance_plan"),
        layout.table("gold", "fact_plan_status"),
    )
    if spark.table(status).where(F.col("date_key") == key_of(date)).limit(1).count():
        return f"{date}: already planned"
    config, costs = load_config(), load_costs()
    snapshot = to_pandas(
        spark.table(layout.table("gold", "decision_snapshot"))
        .where(F.col("snapshot_date") == F.lit(str(date)).cast("date"))
        .select("aircraft_id", "base", "status", "last_cycle")
    )
    predictions = to_pandas(predictions_of(spark, layout, date)).set_index("aircraft_id")
    if snapshot.empty or predictions.empty:
        raise RuntimeError(f"{date} hasn't been frozen and predicted yet")
    events = to_pandas(events_until(spark, layout, date))
    before = spark.table(plans).where(F.col("date_key") == key_of(date - dt.timedelta(days=1)))
    yesterday = to_pandas(before)

    made = []
    for scenario in scenarios():
        view = tomorrow_morning(snapshot, events, config, date, scenario)
        mine = yesterday[yesterday["scenario_key"] == scenario.key]
        settings = PlannerSettings(**weights_for(scenario.key))
        made.append(plan_tonight(view, predictions, config, costs, settings, scenario, mine))
    swaps, states, limits = (
        pd.concat([tables[n] for tables in made], ignore_index=True) for n in range(3)
    )

    # The status table is written last and marks the day as done. If a run stops in between, the
    # next one replaces its half-finished rows.
    for table, rows, schema in (
        (plans, swaps, PLAN_SCHEMA),
        (layout.table("gold", "fact_plan_capacity"), limits, CAPACITY_SCHEMA),
    ):
        spark.createDataFrame(rows, schema).write.format("delta").mode("overwrite").option(
            "replaceWhere", f"date_key = {key_of(date)}"
        ).saveAsTable(table)
    states = states.astype({"gap": object}).where(states.notna(), None)
    spark.createDataFrame(states, STATUS_SCHEMA).write.format("delta").mode("append").saveAsTable(
        status
    )
    usual = scenario_table(config).query("is_default")["scenario_key"].item()
    counts = states[states["scenario_key"] == usual]["status"].value_counts().to_dict()
    return f"{date}: {(swaps['scenario_key'] == usual).sum()} swaps planned, {counts}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=["dev", "prod"], required=True)
    parser.add_argument("--date", required=True, help="one date, or several separated by commas")
    args = parser.parse_args()
    spark = SparkSession.builder.getOrCreate()
    layout = databricks_layout(args.target, "")
    create_tables(spark, layout)
    # In order, because every plan may fall back on the one from the day before.
    for date in sorted(dt.date.fromisoformat(text) for text in args.date.split(",")):
        print(plan_day(spark, layout, date))


if __name__ == "__main__":
    main()
