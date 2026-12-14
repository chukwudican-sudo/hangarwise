"""Silver readings: one trusted row per flight, and a record of every row that wasn't used.

How a date is processed:
  1. Find the readings that received a row on this arrival date.
  2. For those readings, look at every version that ever landed, not only today's.
  3. Pick the version to keep, by fixed rules.
  4. MERGE the kept rows into sensor_readings, and the others into quarantine with a reason.

Step 2 is what makes this safe to rerun. The result depends only on what is in bronze, never on the
order or the number of times the job ran.
"""

from pyspark.sql import Column, DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from pipelines.bronze import READING_COLUMNS, SENSORS, SETTINGS
from pipelines.layout import Layout

KEY = ["engine_lifecycle_id", "cycle"]
MEASURES = [*SETTINGS, *SENSORS]
SCHEMA = (
    "aircraft_id STRING, engine_serial STRING, engine_lifecycle_id STRING, cycle INT,"
    " event_time TIMESTAMP, " + ", ".join(f"{name} DOUBLE" for name in MEASURES)
)


def create_tables(spark: SparkSession, layout: Layout) -> None:
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {layout.table('silver', 'sensor_readings')} ({SCHEMA},"
        " arrival_time TIMESTAMP, first_arrival_time TIMESTAMP, first_arrival_date DATE,"
        " source_file STRING,"
        " corrected BOOLEAN) USING DELTA"
    )
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {layout.table('silver', 'quarantine')}"
        " (engine_lifecycle_id STRING, cycle INT, reason STRING, source_file STRING, raw STRING,"
        " kept_file STRING, arrival_date DATE) USING DELTA"
    )


def parse_readings(bronze: DataFrame) -> DataFrame:
    """Give bronze rows their types. A line without its key or its time can't be used."""
    parsed = bronze.withColumn("r", F.from_json("raw", SCHEMA))
    usable = F.col("r.engine_lifecycle_id").isNotNull() & F.col("r.cycle").isNotNull()
    return parsed.select(
        "r.*",
        "feed",
        "raw",
        "source_file",
        "arrival_time",
        "arrival_date",
        (usable & F.col("r.event_time").isNotNull()).alias("readable"),
    )


def _same_values(other: str) -> Column:
    """True if a row holds the same values as the kept row. Two empty values count as equal."""
    return F.struct(*READING_COLUMNS).eqNullSafe(F.col(other))


def choose(versions: DataFrame) -> DataFrame:
    """Mark for every version of a reading whether it is kept, and if not, why."""
    correction = F.col("feed") == "corrections"
    order = Window.partitionBy(*KEY).orderBy(
        correction.desc(),
        # The newest correction wins, but for normal rows it is the earliest that wins.
        F.when(correction, F.col("arrival_time")).desc_nulls_last(),
        "arrival_time",
        "source_file",
        # Only matters for two versions in one file. It keeps the choice the same on every run.
        "raw",
    )
    whole = Window.partitionBy(*KEY)
    ranked = (
        versions.withColumn("rank", F.row_number().over(order))
        .withColumn("first_arrival_time", F.min("arrival_time").over(whole))
        .withColumn("first_arrival_date", F.min("arrival_date").over(whole))
    )
    kept = F.when(F.col("rank") == 1, F.struct(*READING_COLUMNS))
    ranked = (
        ranked.withColumn("kept_values", F.first(kept, ignorenulls=True).over(whole))
        .withColumn(
            "kept_file",
            F.first(F.when(F.col("rank") == 1, F.col("source_file")), ignorenulls=True).over(whole),
        )
        .withColumn("corrected", F.max((F.col("rank") == 1) & correction).over(whole))
    )
    return ranked.withColumn(
        "reason",
        F.when(F.col("rank") == 1, F.lit(None))
        .when(_same_values("kept_values"), "exact_duplicate")
        .when(F.col("corrected"), "replaced_by_correction")
        .otherwise("conflicting_duplicate"),
    )


def update_readings(spark: SparkSession, layout: Layout, *arrival_dates: str) -> None:
    """Bring silver up to date with everything that landed on these dates."""
    create_tables(spark, layout)
    bronze = spark.table(layout.table("bronze", "bronze_sensor_readings"))
    rows = parse_readings(bronze)
    today = rows.where(F.col("arrival_date").cast("string").isin(*arrival_dates))
    touched = today.where("readable").select(*KEY).distinct()
    versions = choose(rows.where("readable").join(touched, KEY, "left_semi"))
    _merge_readings(spark, layout, versions.where("reason IS NULL"))
    _merge_quarantine(spark, layout, versions, today.where("NOT readable"))


def _merge_readings(spark: SparkSession, layout: Layout, kept: DataFrame) -> None:
    columns = [
        *READING_COLUMNS,
        "arrival_time",
        "first_arrival_time",
        "first_arrival_date",
        "source_file",
        "corrected",
    ]
    kept.select(*columns).createOrReplaceTempView("kept_readings")
    changed = " OR ".join(f"NOT (t.{name} <=> s.{name})" for name in columns)
    # Rows that are already right are left alone, so a rerun doesn't rewrite any files.
    spark.sql(
        f"""
        MERGE INTO {layout.table("silver", "sensor_readings")} t
        USING kept_readings s
        ON t.engine_lifecycle_id = s.engine_lifecycle_id AND t.cycle = s.cycle
        WHEN MATCHED AND ({changed}) THEN UPDATE SET *
        WHEN NOT MATCHED THEN INSERT *
        """
    )


def _merge_quarantine(
    spark: SparkSession, layout: Layout, versions: DataFrame, unreadable: DataFrame
) -> None:
    columns = [*KEY, "reason", "source_file", "raw", "kept_file", "arrival_date"]
    bad = unreadable.withColumn("reason", F.lit("unreadable")).withColumn(
        "kept_file", F.lit(None).cast("string")
    )
    # One row per line. If one file holds the same line twice, the unused copy is the one to record.
    same_line = Window.partitionBy("source_file", "raw").orderBy(F.col("reason").desc_nulls_last())
    judged = versions.select(*columns).unionByName(bad.select(*columns))
    judged.withColumn("n", F.row_number().over(same_line)).where("n = 1").drop(
        "n"
    ).createOrReplaceTempView("judged_rows")
    spark.sql(
        f"""
        MERGE INTO {layout.table("silver", "quarantine")} t
        USING judged_rows s
        ON t.source_file = s.source_file AND t.raw = s.raw
        WHEN MATCHED AND s.reason IS NULL THEN DELETE
        WHEN MATCHED AND NOT (t.reason <=> s.reason AND t.kept_file <=> s.kept_file)
          THEN UPDATE SET *
        WHEN NOT MATCHED AND s.reason IS NOT NULL THEN INSERT *
        """
    )
