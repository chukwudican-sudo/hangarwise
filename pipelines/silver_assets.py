"""Silver assets: which engine was on which aircraft, at which base, and when (Type 2).

Each asset event holds the full state of one aircraft after a change. A state is valid until the
next event of the same aircraft. An aircraft's periods are always rebuilt from all its events, so an
event that arrives late still ends up in the right place, and a rerun changes nothing.
"""

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from pipelines.layout import Layout

STATE = [
    "tail_number",
    "operator",
    "engine_model",
    "base",
    "engine_serial",
    "engine_lifecycle_id",
]
EVENT_SCHEMA = (
    "event_id STRING, event_time TIMESTAMP, change STRING, aircraft_id STRING, "
    + ", ".join(f"{name} STRING" for name in STATE)
    + ", engine_install_time TIMESTAMP"
)
MAINTENANCE_SCHEMA = (
    "event_id STRING, event_time TIMESTAMP, event_type STRING, reason STRING, aircraft_id STRING,"
    " base STRING, engine_serial STRING, engine_lifecycle_id STRING, cycles INT"
)
COLUMNS = ["aircraft_id", *STATE, "engine_install_time", "valid_from", "valid_to", "is_current"]


def create_tables(spark: SparkSession, layout: Layout) -> None:
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {layout.table('silver', 'assets')} (aircraft_id STRING, "
        + ", ".join(f"{name} STRING" for name in STATE)
        + ", engine_install_time TIMESTAMP, valid_from TIMESTAMP, valid_to TIMESTAMP,"
        " is_current BOOLEAN) USING DELTA"
    )
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {layout.table('silver', 'maintenance_events')}"
        f" ({MAINTENANCE_SCHEMA}) USING DELTA"
    )


def periods(events: DataFrame) -> DataFrame:
    """Turn events into periods: each one lasts until the aircraft's next event."""
    # Two changes of one aircraft can share a time, for example an engine installed and a move on
    # the same morning. Only the state after the last of them ever lasted, so keep that one.
    last = Window.partitionBy("aircraft_id", "event_time").orderBy(F.col("event_id").desc())
    by_time = Window.partitionBy("aircraft_id").orderBy("event_time")
    return (
        events.withColumn("n", F.row_number().over(last))
        .where("n = 1")
        .withColumn("valid_from", F.col("event_time"))
        .withColumn("valid_to", F.lead("event_time").over(by_time))
        .withColumn("is_current", F.col("valid_to").isNull())
        .select(*COLUMNS)
    )


def _events(spark: SparkSession, layout: Layout, table: str, schema: str) -> DataFrame:
    bronze = spark.table(layout.table("bronze", table))
    parsed = bronze.select("arrival_date", F.from_json("raw", schema).alias("e"))
    return parsed.select("arrival_date", "e.*").where(
        "event_id IS NOT NULL AND event_time IS NOT NULL"
    )


def update_assets(spark: SparkSession, layout: Layout, *arrival_dates: str) -> None:
    """Rebuild the periods of every aircraft that had an event on these dates."""
    create_tables(spark, layout)
    events = _events(spark, layout, "bronze_asset_events", EVENT_SCHEMA).dropDuplicates(
        ["event_id"]
    )
    today = events.where(F.col("arrival_date").cast("string").isin(*arrival_dates))
    touched = today.select("aircraft_id").distinct()
    periods(events.join(touched, "aircraft_id", "left_semi")).createOrReplaceTempView("new_periods")
    changed = " OR ".join(f"NOT (t.{name} <=> s.{name})" for name in COLUMNS)
    spark.sql(
        f"""
        MERGE INTO {layout.table("silver", "assets")} t
        USING new_periods s
        ON t.aircraft_id = s.aircraft_id AND t.valid_from = s.valid_from
        WHEN MATCHED AND ({changed}) THEN UPDATE SET *
        WHEN NOT MATCHED THEN INSERT *
        """
    )


def update_maintenance(spark: SparkSession, layout: Layout, *arrival_dates: str) -> None:
    """Add these dates' maintenance events, once each."""
    create_tables(spark, layout)
    events = _events(spark, layout, "bronze_maintenance_events", MAINTENANCE_SCHEMA)
    events.where(F.col("arrival_date").cast("string").isin(*arrival_dates)).drop(
        "arrival_date"
    ).dropDuplicates(["event_id"]).createOrReplaceTempView("new_events")
    spark.sql(
        f"""
        MERGE INTO {layout.table("silver", "maintenance_events")} t
        USING new_events s ON t.event_id = s.event_id
        WHEN NOT MATCHED THEN INSERT *
        """
    )


def with_assets(facts: DataFrame, assets: DataFrame, columns: list[str]) -> DataFrame:
    """As-of join: add what was true about the aircraft at the time of each row."""
    a = assets.select(F.col("aircraft_id").alias("_aircraft"), "valid_from", "valid_to", *columns)
    return facts.join(
        a,
        (facts["aircraft_id"] == a["_aircraft"])
        & (facts["event_time"] >= a["valid_from"])
        & (a["valid_to"].isNull() | (facts["event_time"] < a["valid_to"])),
        "left",
    ).drop("_aircraft", "valid_from", "valid_to")


def with_model(spark: SparkSession, layout: Layout, readings: DataFrame) -> DataFrame:
    """Add the engine model of each aircraft. It never changes, so no as-of join is needed."""
    assets = spark.table(layout.table("silver", "assets"))
    return readings.join(assets.select("aircraft_id", "engine_model").distinct(), "aircraft_id")
