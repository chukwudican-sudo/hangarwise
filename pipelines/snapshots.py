"""Decision snapshots: what was known about every engine on the evening of one simulated day.

Why: a plan made on January 10 must be judged on what was known on January 10. Silver and gold keep
improving as late data comes in, so they can't answer that question. A snapshot is written once and
never touched again.
"""

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from pipelines.features import FEATURES, make_features
from pipelines.gold import KEY, Reference
from pipelines.layout import Layout
from pipelines.silver_assets import with_model
from quality.checks import find_flags
from quality.limits import Limits

TABLE = "decision_snapshot"
RATE_DAYS = 28


def create_table(spark: SparkSession, layout: Layout) -> None:
    features = ", ".join(f"{name} DOUBLE" for name in FEATURES)
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {layout.table('gold', TABLE)} (snapshot_date DATE,"
        " engine_lifecycle_id STRING, aircraft_id STRING, engine_model STRING, base STRING,"
        f" status STRING, last_cycle INT, flights_per_day DOUBLE, regime INT, {features},"
        " masked_values INT) USING DELTA CLUSTER BY (snapshot_date, engine_lifecycle_id)"
    )


def arrived_by(readings: DataFrame, date: str) -> DataFrame:
    """Readings whose current version had arrived by the end of the day.

    A reading that was corrected later is left out: its old value was wrong, and its new value
    wasn't known yet.
    """
    end = F.date_add(F.lit(date).cast("date"), 1).cast("timestamp")
    return readings.where(F.col("arrival_time") <= end)


def installed_on(spark: SparkSession, layout: Layout, date: str) -> DataFrame:
    """Every engine that was on an aircraft at the end of the day, and whether it had failed."""
    end = F.date_add(F.lit(date).cast("date"), 1).cast("timestamp")
    assets = spark.table(layout.table("silver", "assets")).where(
        (F.col("valid_from") < end)
        & (F.col("valid_to").isNull() | (F.col("valid_to") >= end))
        & F.col("engine_lifecycle_id").isNotNull()
    )
    failed = (
        spark.table(layout.table("silver", "maintenance_events"))
        .where((F.col("event_type") == "failure") & (F.col("event_time") < end))
        .select("engine_lifecycle_id", F.lit("failed").alias("status"))
        .distinct()
    )
    return (
        assets.select("engine_lifecycle_id", "aircraft_id", "engine_model", "base")
        .join(failed, "engine_lifecycle_id", "left")
        .withColumn("status", F.coalesce("status", F.lit("flying")))
    )


def build_snapshot(
    spark: SparkSession, layout: Layout, reference: Reference, limits: Limits, date: str
) -> DataFrame:
    readings = arrived_by(spark.table(layout.table("silver", "sensor_readings")), date)
    engines = installed_on(spark, layout, date)
    mine = with_model(
        spark, layout, readings.join(engines.select("engine_lifecycle_id"), KEY[0], "left_semi")
    )
    # Flags are worked out again from what had arrived. The flag table may know more by now.
    features = make_features(mine, find_flags(mine, limits), list(reference.levels), [])
    last = Window.partitionBy("engine_lifecycle_id").orderBy(F.col("cycle").desc())
    newest = features.withColumn("n", F.row_number().over(last)).where("n = 1")

    recent = readings.where(
        F.col("event_time") >= F.date_sub(F.lit(date).cast("date"), RATE_DAYS - 1)
    )
    rate = recent.groupBy("aircraft_id").agg(
        F.round(F.count("*") / F.countDistinct(F.to_date("event_time")), 4).alias("flights_per_day")
    )
    return (
        engines.join(newest.drop("n", "engine_model"), "engine_lifecycle_id", "left")
        .join(rate, "aircraft_id", "left")
        .select(
            F.lit(date).cast("date").alias("snapshot_date"),
            "engine_lifecycle_id",
            "aircraft_id",
            "engine_model",
            "base",
            "status",
            F.coalesce("cycle", F.lit(0)).alias("last_cycle"),
            "flights_per_day",
            "regime",
            *FEATURES,
            F.coalesce("masked_values", F.lit(0)).alias("masked_values"),
        )
    )


def take_snapshot(
    spark: SparkSession, layout: Layout, reference: Reference, limits: Limits, date: str
) -> bool:
    """Freeze one day. Returns False and changes nothing if that day was already frozen."""
    create_table(spark, layout)
    table = layout.table("gold", TABLE)
    if (
        spark.table(table)
        .where(F.col("snapshot_date") == F.lit(date).cast("date"))
        .limit(1)
        .count()
    ):
        return False
    build_snapshot(spark, layout, reference, limits, date).write.format("delta").mode(
        "append"
    ).saveAsTable(table)
    return True
