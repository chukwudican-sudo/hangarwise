"""Bronze: store every landed line exactly as it arrived, once.

Files are read as plain text and parsed here, instead of letting the file reader do it. The reader
on Databricks is Auto Loader, which doesn't exist anywhere else. This way both places run the same
parsing code, and the local tests prove something about production.
"""

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F

from pipelines.layout import Layout

SENSORS = [f"sensor_{i:02d}" for i in range(1, 22)]
SETTINGS = [f"setting_{i}" for i in range(1, 4)]

READING_COLUMNS = [
    "aircraft_id",
    "engine_serial",
    "engine_lifecycle_id",
    "cycle",
    "event_time",
    *SETTINGS,
    *SENSORS,
]
ASSET_COLUMNS = [
    "event_id",
    "event_time",
    "change",
    "aircraft_id",
    "tail_number",
    "operator",
    "engine_model",
    "base",
    "engine_serial",
    "engine_lifecycle_id",
    "engine_install_time",
]
MAINTENANCE_COLUMNS = [
    "event_id",
    "event_time",
    "event_type",
    "reason",
    "aircraft_id",
    "base",
    "engine_serial",
    "engine_lifecycle_id",
    "cycles",
]

READING_FEEDS = ("readings", "history", "corrections")


def _read_new_lines(spark: SparkSession, layout: Layout, feed: str) -> DataFrame:
    """A stream of all lines in files that haven't been loaded yet."""
    if layout.on_databricks:
        reader = (
            spark.readStream.format("cloudFiles")
            .option("cloudFiles.format", "text")
            # Otherwise the date=... folders would become an extra column.
            .option("cloudFiles.partitionColumns", "")
        )
    else:
        reader = spark.readStream.format("text").option("recursiveFileLookup", "true")
    return (
        reader.option("pathGlobFilter", "*.json")
        .load(f"{layout.landing}/{feed}")
        .select(F.col("value").alias("raw"), F.col("_metadata.file_path").alias("file_path"))
    )


def _arrival_time(source_file: Column, start: str) -> Column:
    """From the file name for readings, from the folder for daily files, else the first day."""
    stamp = F.regexp_extract(source_file, r"_(\d{8}T\d{4})Z", 1)
    folder = F.regexp_extract(source_file, r"date=(\d{4}-\d{2}-\d{2})", 1)
    return (
        F.when(stamp != "", F.to_timestamp(stamp, "yyyyMMdd'T'HHmm"))
        .when(folder != "", F.to_timestamp(folder, "yyyy-MM-dd"))
        .otherwise(F.to_timestamp(F.lit(start), "yyyy-MM-dd"))
    )


def _rescued(raw: Column, known: list[str]) -> Column:
    """Columns that aren't in the contract, or the whole line if it isn't valid JSON."""
    fields = F.from_json(raw, "map<string,string>")
    unknown = F.map_filter(fields, lambda name, _: ~name.isin(known))
    return F.when(fields.isNull(), raw).when(F.size(unknown) > 0, F.to_json(unknown))


def parse(lines: DataFrame, feed: str, known: list[str], start: str) -> DataFrame:
    """Add the bronze columns to raw lines. Needs the columns raw and file_path."""
    # Only the part below the landing folder, so it is the same on every computer.
    source_file = F.regexp_extract("file_path", rf"({feed}/.*)$", 1)
    arrival = _arrival_time(source_file, start)
    table = lines.where(F.trim("raw") != "").select(
        "raw",
        F.lit(feed).alias("feed"),
        source_file.alias("source_file"),
        arrival.alias("arrival_time"),
        # Midnight files hold the last flights of the day that just ended, so they belong to it.
        F.to_date(
            F.when(
                arrival > F.to_timestamp(F.lit(start)), arrival - F.expr("INTERVAL 1 SECOND")
            ).otherwise(arrival)
            if feed in ("readings", "corrections")
            else arrival
        ).alias("arrival_date"),
        # The "try" matters. The normal function stops the whole load at one bad time.
        F.try_to_timestamp(F.get_json_object("raw", "$.event_time")).alias("event_time"),
        _rescued(F.col("raw"), known).alias("_rescued_data"),
    )
    return table if feed in READING_FEEDS else table.drop("feed")


def load_feed(
    spark: SparkSession, layout: Layout, feed: str, table: str, known: list[str], start: str
) -> None:
    """Append everything new from one feed, then stop."""
    query = (
        parse(_read_new_lines(spark, layout, feed), feed, known, start)
        # Always ask for Delta. Local Spark would silently create a Parquet table, where a second
        # stream into the same table skips its first batch and loses data without an error.
        .writeStream.format("delta")
        .option("checkpointLocation", f"{layout.checkpoints}/{table}/{feed}")
        .trigger(availableNow=True)
        .toTable(layout.table("bronze", table))
    )
    query.awaitTermination()


def load_bronze(
    spark: SparkSession, layout: Layout, start: str, feeds: tuple[str, ...] = READING_FEEDS
) -> None:
    """Load every new file of every feed. start: the first simulated day, as yyyy-MM-dd."""
    for feed in feeds:
        load_feed(spark, layout, feed, "bronze_sensor_readings", READING_COLUMNS, start)
    load_feed(spark, layout, "asset_events", "bronze_asset_events", ASSET_COLUMNS, start)
    load_feed(
        spark, layout, "maintenance_events", "bronze_maintenance_events", MAINTENANCE_COLUMNS, start
    )
