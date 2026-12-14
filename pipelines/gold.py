"""Gold: engine features, and the star schema that Power BI reads.

Only runs when the quality gate is open. Like silver, everything is rebuilt for the engines that
were touched, so the result never depends on the order or the number of runs.
"""

from dataclasses import dataclass
from pathlib import Path

import yaml
from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from pipelines.features import FEATURES, healthy_levels, make_features
from pipelines.layout import Layout
from pipelines.silver_assets import with_model

KEY = ["engine_lifecycle_id", "cycle"]
CONFIG = Path(__file__).resolve().parents[1] / "config"
SQL = Path(__file__).resolve().parents[1] / "sql"


@dataclass(frozen=True)
class Reference:
    """What gold needs from config/: base details, and what a healthy engine looks like."""

    bases: tuple[tuple[str, str, float, float, str], ...]
    levels: tuple[tuple[str, int, str, float, float], ...]


def load_reference() -> Reference:
    raw = yaml.safe_load((CONFIG / "simulation.yaml").read_text())
    models = {details["subset"]: model for model, details in raw["engine_models"].items()}
    return Reference(
        bases=tuple(
            (code, b["city"], b["latitude"], b["longitude"], b["engine_model"])
            for code, b in raw["bases"].items()
        ),
        levels=tuple(healthy_levels(models)),
    )


def date_key(column: str):
    """A date as a number, like 20260105. Easy to read, and fast to join in Power BI."""
    return F.date_format(column, "yyyyMMdd").cast("int")


def create_tables(spark: SparkSession, layout: Layout) -> None:
    features = ", ".join(f"{name} DOUBLE" for name in FEATURES)
    tables = {
        "engine_features": (
            "engine_lifecycle_id STRING, cycle INT, engine_model STRING, aircraft_id STRING,"
            f" event_time TIMESTAMP, first_arrival_date DATE, regime INT, {features},"
            " masked_values INT",
            "engine_lifecycle_id, event_time",
        ),
        "dim_engine": (
            "engine_key STRING, engine_lifecycle_id STRING, engine_serial STRING,"
            " aircraft_id STRING, tail_number STRING, operator STRING, engine_model STRING,"
            " base STRING, engine_install_time TIMESTAMP, valid_from TIMESTAMP,"
            " valid_to TIMESTAMP, is_current BOOLEAN",
            "engine_key",
        ),
        "dim_base": (
            "base_key STRING, city STRING, latitude DOUBLE, longitude DOUBLE, engine_model STRING",
            None,
        ),
        "dim_date": (
            "date_key INT, date DATE, year INT, month INT, month_name STRING, week INT,"
            " weekday STRING, simulated_day INT",
            None,
        ),
        "fact_engine_cycle": (
            "engine_lifecycle_id STRING, cycle INT, engine_key STRING, base_key STRING,"
            " date_key INT, event_time TIMESTAMP, hours_to_arrive DOUBLE, corrected BOOLEAN,"
            " flagged_sensors INT",
            "engine_lifecycle_id, date_key",
        ),
        "fact_aircraft_day": (
            "aircraft_id STRING, date_key INT, base_key STRING, status STRING, flights INT",
            "date_key, aircraft_id",
        ),
        "fact_maintenance_event": (
            "event_id STRING, engine_key STRING, base_key STRING, date_key INT,"
            " event_time TIMESTAMP, event_type STRING, reason STRING, cycles INT",
            "date_key",
        ),
        "fact_dq_check": (
            "date_key INT, check_name STRING, scope STRING, base_key STRING, severity STRING,"
            " passed BOOLEAN, rows_checked LONG, rows_affected LONG, details STRING",
            "date_key",
        ),
    }
    for name, (columns, cluster) in tables.items():
        spark.sql(
            f"CREATE TABLE IF NOT EXISTS {layout.table('gold', name)} ({columns}) USING DELTA"
            + (f" CLUSTER BY ({cluster})" if cluster else "")
        )


def merge(spark: SparkSession, target: str, rows: DataFrame, keys: list[str]) -> None:
    """Insert new rows and update changed ones. Rows that are already right are left alone."""
    rows.createOrReplaceTempView("new_rows")
    on = " AND ".join(f"t.{k} <=> s.{k}" for k in keys)
    changed = " OR ".join(f"NOT (t.{c} <=> s.{c})" for c in rows.columns if c not in keys)
    spark.sql(
        f"MERGE INTO {target} t USING new_rows s ON {on}"
        f" WHEN MATCHED AND ({changed}) THEN UPDATE SET *"
        " WHEN NOT MATCHED THEN INSERT *"
    )


def touched_lives(spark: SparkSession, layout: Layout, *dates: str) -> DataFrame:
    """Engine lives that something arrived about on these dates.

    Maintenance events count too. An engine that comes off in the morning doesn't fly that day, so
    without them its swap would never reach gold.
    """
    landed = F.col("arrival_date").cast("string").isin(*dates)
    parts = [
        spark.table(layout.table("bronze", name))
        .where(landed)
        .select(F.get_json_object("raw", "$.engine_lifecycle_id").alias(KEY[0]))
        for name in ("bronze_sensor_readings", "bronze_asset_events", "bronze_maintenance_events")
    ]
    together = parts[0].unionByName(parts[1]).unionByName(parts[2])
    return together.where(f"{KEY[0]} IS NOT NULL").distinct()


def update_features(spark: SparkSession, layout: Layout, reference: Reference, *dates: str) -> None:
    """Rebuild the features of every touched engine life, so a late flight counts everywhere."""
    lives = touched_lives(spark, layout, *dates)
    readings = spark.table(layout.table("silver", "sensor_readings")).join(
        lives, KEY[0], "left_semi"
    )
    flags = spark.table(layout.table("silver", "sensor_flags")).join(lives, KEY[0], "left_semi")
    rows = make_features(
        with_model(spark, layout, readings),
        flags,
        list(reference.levels),
        ["aircraft_id", "event_time", "first_arrival_date"],
    )
    merge(spark, layout.table("gold", "engine_features"), rows, KEY)


# --- Dimensions -------------------------------------------------------------------------------


def update_dimensions(
    spark: SparkSession, layout: Layout, reference: Reference, start: str, days: int
) -> None:
    """dim_engine from the Type 2 assets, dim_base from config, and a calendar."""
    assets = spark.table(layout.table("silver", "assets")).where("engine_lifecycle_id IS NOT NULL")
    engines = assets.select(
        F.concat_ws("@", "engine_lifecycle_id", F.date_format("valid_from", "yyyyMMddHHmm")).alias(
            "engine_key"
        ),
        "engine_lifecycle_id",
        "engine_serial",
        "aircraft_id",
        "tail_number",
        "operator",
        "engine_model",
        "base",
        "engine_install_time",
        "valid_from",
        "valid_to",
        "is_current",
    )
    merge(spark, layout.table("gold", "dim_engine"), engines, ["engine_key"])

    bases = spark.createDataFrame(
        list(reference.bases),
        "base_key STRING, city STRING, latitude DOUBLE, longitude DOUBLE, engine_model STRING",
    )
    merge(spark, layout.table("gold", "dim_base"), bases, ["base_key"])

    # Two years before the start covers the history of every engine. Sixty days after the end leaves
    # room for plans that look past the last simulated day.
    first = F.date_sub(F.lit(start).cast("date"), 730)
    calendar = spark.range(730 + days + 60).select(
        F.date_add(first, F.col("id").cast("int")).alias("date")
    )
    calendar = calendar.select(
        date_key("date").alias("date_key"),
        "date",
        F.year("date").alias("year"),
        F.month("date").alias("month"),
        F.date_format("date", "MMMM").alias("month_name"),
        F.weekofyear("date").alias("week"),
        F.date_format("date", "EEEE").alias("weekday"),
        (F.datediff("date", F.lit(start).cast("date")) + 1).alias("simulated_day"),
    )
    merge(spark, layout.table("gold", "dim_date"), calendar, ["date_key"])


def with_engine_key(facts: DataFrame, engines: DataFrame, keys: list[str]) -> DataFrame:
    """Add the dim_engine row that was valid for this engine at the time of the fact.

    When an engine comes off, its last period ends at that very moment. So take the latest period of
    this engine life that had started by then, instead of asking which one is still open.
    """
    e = engines.select(
        F.col("engine_lifecycle_id").alias("_life"),
        "engine_key",
        F.col("base").alias("base_key"),
        F.col("valid_from").alias("_from"),
    )
    newest = Window.partitionBy(*keys).orderBy(F.col("_from").desc())
    return (
        facts.join(
            e,
            (facts["engine_lifecycle_id"] == e["_life"]) & (facts["event_time"] >= e["_from"]),
            "left",
        )
        .withColumn("_n", F.row_number().over(newest))
        .where("_n = 1")
        .drop("_n", "_life", "_from")
    )


# --- Facts ------------------------------------------------------------------------------------


def update_facts(spark: SparkSession, layout: Layout, *dates: str) -> None:
    engines = spark.table(layout.table("gold", "dim_engine"))
    lives = touched_lives(spark, layout, *dates)

    readings = spark.table(layout.table("silver", "sensor_readings")).join(
        lives, KEY[0], "left_semi"
    )
    flags = spark.table(layout.table("silver", "sensor_flags")).join(lives, KEY[0], "left_semi")
    counted = flags.groupBy(*KEY).agg(F.countDistinct("sensor").cast("int").alias("flagged"))
    flown = with_engine_key(readings, engines, KEY).join(counted, KEY, "left")
    seconds = F.unix_timestamp("first_arrival_time") - F.unix_timestamp("event_time")
    cycles = flown.select(
        *KEY,
        "engine_key",
        "base_key",
        date_key("event_time").alias("date_key"),
        "event_time",
        F.round(seconds / 3600, 3).alias("hours_to_arrive"),
        "corrected",
        F.coalesce("flagged", F.lit(0)).alias("flagged_sensors"),
    )
    merge(spark, layout.table("gold", "fact_engine_cycle"), cycles, KEY)

    events = spark.table(layout.table("silver", "maintenance_events")).join(
        lives, KEY[0], "left_semi"
    )
    maintenance = with_engine_key(events.drop("base"), engines, ["event_id"]).select(
        "event_id",
        "engine_key",
        "base_key",
        date_key("event_time").alias("date_key"),
        "event_time",
        "event_type",
        "reason",
        "cycles",
    )
    merge(spark, layout.table("gold", "fact_maintenance_event"), maintenance, ["event_id"])

    checks = spark.table(layout.table("silver", "dq_results")).select(
        date_key("arrival_date").alias("date_key"),
        "check_name",
        "scope",
        F.when(F.col("scope") != "all", F.col("scope")).alias("base_key"),
        "severity",
        "passed",
        "rows_checked",
        "rows_affected",
        "details",
    )
    merge(
        spark,
        layout.table("gold", "fact_dq_check"),
        checks,
        ["date_key", "check_name", "scope"],
    )


def update_aircraft_days(spark: SparkSession, layout: Layout, start: str, *dates: str) -> None:
    """What every aircraft did on each day: fly, wait for a repair, or stand in the hangar."""
    readings = spark.table(layout.table("silver", "sensor_readings"))
    arrived = readings.where(F.col("first_arrival_date").cast("string").isin(*dates))
    # A late flight changes the count of the day it flew, not of the day it arrived.
    days = (
        arrived.select(F.to_date("event_time").alias("date"))
        .unionByName(
            spark.createDataFrame([(d,) for d in dates], "date STRING").select(
                F.col("date").cast("date").alias("date")
            )
        )
        .where(F.col("date") >= F.lit(start).cast("date"))
        .distinct()
    )
    noon = F.col("date").cast("timestamp") + F.expr("INTERVAL 12 HOURS")
    a = spark.table(layout.table("silver", "assets"))
    state = days.join(
        a, (noon >= a["valid_from"]) & (a["valid_to"].isNull() | (noon < a["valid_to"]))
    ).select("date", "aircraft_id", "base", "engine_lifecycle_id")
    failures = (
        spark.table(layout.table("silver", "maintenance_events"))
        .where("event_type = 'failure'")
        .select("engine_lifecycle_id", F.col("event_time").alias("failed_at"))
    )
    flights = readings.groupBy("aircraft_id", F.to_date("event_time").alias("date")).agg(
        F.count("*").cast("int").alias("flights")
    )
    rows = (
        state.join(failures, "engine_lifecycle_id", "left")
        .join(flights, ["aircraft_id", "date"], "left")
        .select(
            "aircraft_id",
            date_key("date").alias("date_key"),
            F.col("base").alias("base_key"),
            F.when(F.col("engine_lifecycle_id").isNull(), "in_hangar")
            .when(F.col("failed_at") < noon, "waiting")
            .otherwise("available")
            .alias("status"),
            F.coalesce("flights", F.lit(0)).alias("flights"),
        )
    )
    merge(spark, layout.table("gold", "fact_aircraft_day"), rows, ["aircraft_id", "date_key"])


def create_views(spark: SparkSession, layout: Layout) -> None:
    """The KPI views in sql/. One statement per file, with {gold} for the schema name."""
    for path in sorted(SQL.glob("*.sql")):
        spark.sql(path.read_text().replace("{gold}", layout.schema("gold")))


def update_gold(
    spark: SparkSession, layout: Layout, reference: Reference, start: str, days: int, *dates: str
) -> None:
    """Bring features, dimensions and facts up to date. start and days: the simulated period."""
    create_tables(spark, layout)
    update_features(spark, layout, reference, *dates)
    update_dimensions(spark, layout, reference, start, days)
    update_facts(spark, layout, *dates)
    update_aircraft_days(spark, layout, start, *dates)
    create_views(spark, layout)
