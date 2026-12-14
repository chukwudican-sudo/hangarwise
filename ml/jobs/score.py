"""Databricks job: predict remaining life for one or more frozen days, with the current champion.

Runs as the pipeline login, which can't read the labels. A day that already has predictions from a
model version is left alone, so running it again changes nothing.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

# The job starts as a single file, so tell Python where the project's packages are.
sys.path.insert(0, str(Path(sys.argv[0]).resolve().parents[2]))

import mlflow  # noqa: E402
from pyspark.sql import SparkSession, Window  # noqa: E402
from pyspark.sql import functions as F  # noqa: E402

from ml.model import RulModel  # noqa: E402
from ml.registry import Registry  # noqa: E402
from ml.score import score  # noqa: E402
from pipelines.layout import Layout, databricks_layout  # noqa: E402
from pipelines.tables import to_pandas  # noqa: E402

SCHEMA = (
    "date_key INT, engine_lifecycle_id STRING, engine_key STRING, base_key STRING,"
    " model_version INT, last_cycle INT, rul_p10 DOUBLE, rul_p50 DOUBLE, rul_p90 DOUBLE,"
    " rul_point DOUBLE, days_p10 DOUBLE, days_p50 DOUBLE, health_band STRING, reason_1 STRING,"
    " reason_2 STRING, reason_3 STRING"
)


def predict_days(
    spark: SparkSession,
    layout: Layout,
    load: Callable[[int], RulModel],
    version: int,
    dates: list[str],
) -> str:
    """Predict every one of these days that this version hasn't predicted yet."""
    target = layout.table("gold", "fact_rul_prediction")
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {target} ({SCHEMA}) USING DELTA"
        " CLUSTER BY (date_key, engine_lifecycle_id)"
    )
    done = (
        spark.table(target).where(F.col("model_version") == version).select("date_key").distinct()
    )
    frozen = spark.table(layout.table("gold", "decision_snapshot")).where(
        F.col("snapshot_date").cast("string").isin(*dates)
    )
    frozen = frozen.withColumn("date_key", F.date_format("snapshot_date", "yyyyMMdd").cast("int"))
    missing = set(dates) - {str(r[0]) for r in frozen.select("snapshot_date").distinct().collect()}
    if missing:
        raise RuntimeError(f"These days haven't been frozen yet: {sorted(missing)}")

    engines = spark.table(layout.table("gold", "dim_engine")).select(
        "engine_lifecycle_id", "engine_key", "valid_from"
    )
    evening = F.date_add("snapshot_date", 1).cast("timestamp")
    newest = Window.partitionBy("snapshot_date", "engine_lifecycle_id").orderBy(
        F.col("valid_from").desc()
    )
    todo = to_pandas(
        frozen.join(done, "date_key", "left_anti")
        .join(engines, "engine_lifecycle_id")
        .where(F.col("valid_from") < evening)
        .withColumn("n", F.row_number().over(newest))
        .where("n = 1")
        .drop("n", "valid_from", "date_key")
    )
    if todo.empty:
        return f"version {version} has already predicted every one of these days"
    table = score(load(version), version, todo)
    rows = spark.createDataFrame(table, SCHEMA)
    rows.write.format("delta").mode("append").saveAsTable(target)
    bands = table["health_band"].value_counts().to_dict()
    return f"{','.join(dates)}: {len(table)} predictions with version {version}. {bands}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=["dev", "prod"], required=True)
    parser.add_argument("--date", required=True, help="one date, or several separated by commas")
    args = parser.parse_args()

    spark = SparkSession.builder.getOrCreate()
    layout = databricks_layout(args.target, "")
    mlflow.set_registry_uri("databricks-uc")
    registry = Registry(layout.table("ml", "rul_model"))
    version = registry.version_of("champion")
    if version is None:
        raise RuntimeError("There is no champion model yet. Train one first")
    print(predict_days(spark, layout, registry.load, version, args.date.split(",")))


if __name__ == "__main__":
    main()
