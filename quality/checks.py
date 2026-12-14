"""The quality checks. Each one looks at one arrival date and says what it found.

Checks read silver and bronze, never the simulator's fault log. They write to dq_results on every
run, also when nothing is wrong, so "no problems" can be told apart from "nobody looked".
"""

from dataclasses import dataclass

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from pipelines.bronze import SENSORS
from pipelines.layout import Layout
from pipelines.silver_assets import with_assets
from quality.limits import Limits

KEY = ["engine_lifecycle_id", "cycle"]
# The six flying conditions, told apart by altitude in thousands of feet (setting_1).
ALTITUDES = [0.0, 10.0, 20.0, 25.0, 35.0, 42.0]
# A reading normally lands at the end of the hour of its flight. Later than this is late.
LATE_AFTER = "INTERVAL 61 MINUTES"

RESULT_SCHEMA = (
    "arrival_date DATE, check_name STRING, scope STRING, severity STRING, passed BOOLEAN,"
    " rows_checked LONG, rows_affected LONG, details STRING"
)


@dataclass(frozen=True)
class Result:
    check_name: str
    scope: str
    severity: str
    passed: bool
    rows_checked: int
    rows_affected: int
    details: str


def create_tables(spark: SparkSession, layout: Layout) -> None:
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {layout.table('silver', 'dq_results')} ({RESULT_SCHEMA})"
        " USING DELTA"
    )
    spark.sql(
        f"CREATE TABLE IF NOT EXISTS {layout.table('silver', 'sensor_flags')}"
        " (engine_lifecycle_id STRING, cycle INT, sensor STRING, reason STRING) USING DELTA"
    )


def _on(date: str):
    return F.col("arrival_date") == F.lit(date).cast("date")


def _known_by(spark: SparkSession, layout: Layout, date: str) -> DataFrame:
    """Readings that had arrived by the end of a day, plus all corrections.

    Corrections always count. They are the reason to check an old day again.
    """
    readings = spark.table(layout.table("silver", "sensor_readings"))
    return readings.where(
        (F.col("first_arrival_date") <= F.lit(date).cast("date")) | F.col("corrected")
    )


def _first_seen_on(spark: SparkSession, layout: Layout, date: str) -> DataFrame:
    """The readings a day's run is responsible for: those first seen on that day.

    A correction doesn't move a reading to a later day. So checking the same day again after a
    correction looks at the same readings, with their new values.
    """
    readings = spark.table(layout.table("silver", "sensor_readings"))
    return readings.where(F.col("first_arrival_date") == F.lit(date).cast("date"))


def _with_model(spark: SparkSession, layout: Layout, readings: DataFrame) -> DataFrame:
    assets = spark.table(layout.table("silver", "assets"))
    return readings.join(assets.select("aircraft_id", "engine_model").distinct(), "aircraft_id")


# --- Rows that couldn't be used ---------------------------------------------------------------


def check_rows(spark: SparkSession, layout: Layout, date: str) -> list[Result]:
    """Counts what silver already decided, plus columns nobody announced and late readings."""
    bronze = spark.table(layout.table("bronze", "bronze_sensor_readings")).where(_on(date))
    late = (F.col("feed") == "readings") & (
        F.col("arrival_time") > F.col("event_time") + F.expr(LATE_AFTER)
    )
    readable = F.from_json("raw", "map<string,string>").isNotNull()
    row = bronze.agg(
        F.count("*").alias("landed"),
        F.count_if(F.col("_rescued_data").isNotNull() & readable).alias("unexpected"),
        F.count_if(late).alias("late"),
    ).first()
    reasons = {
        r["reason"]: r["count"]
        for r in spark.table(layout.table("silver", "quarantine"))
        .where(_on(date))
        .groupBy("reason")
        .count()
        .collect()
    }

    def result(name: str, severity: str, found: int, text: str, passed: bool | None = None):
        ok = found == 0 if passed is None else passed
        return Result(name, "all", severity, ok, row["landed"], found, f"{found} {text}")

    replaced = reasons.get("replaced_by_correction", 0)
    return [
        result("unreadable_rows", "quarantine", reasons.get("unreadable", 0), "lines unreadable"),
        result("exact_duplicates", "quarantine", reasons.get("exact_duplicate", 0), "exact copies"),
        result(
            "conflicting_duplicates",
            "quarantine",
            reasons.get("conflicting_duplicate", 0),
            "copies with other values",
        ),
        result("replaced_rows", "info", replaced, "rows replaced by a corrected file", passed=True),
        result("unexpected_columns", "warn", row["unexpected"], "rows with an unknown column"),
        result("late_readings", "info", row["late"], "readings arrived late", passed=True),
    ]


# --- Sensors that can't be trusted ------------------------------------------------------------


def find_flags(readings: DataFrame, limits: Limits) -> DataFrame:
    """Every empty or stuck sensor value. readings needs the column engine_model."""
    spark = readings.sparkSession
    values = readings.select(*KEY, "engine_model", *SENSORS).unpivot(
        [*KEY, "engine_model"], SENSORS, "sensor", "value"
    )
    dropout = values.where("value IS NULL").select(*KEY, "sensor", F.lit("dropout").alias("reason"))

    lively = F.broadcast(
        spark.createDataFrame(list(limits.lively_sensors), "engine_model STRING, sensor STRING")
    )
    one_sensor = Window.partitionBy("engine_lifecycle_id", "sensor").orderBy("cycle")
    present = values.where("value IS NOT NULL").join(lively, ["engine_model", "sensor"])
    # Number the stretches of equal values: the number goes up each time the value changes.
    changed = F.coalesce(F.col("value") != F.lag("value").over(one_sensor), F.lit(True))
    stretches = present.withColumn("changed", changed.cast("int")).withColumn(
        "stretch", F.sum("changed").over(one_sensor)
    )
    stretch = Window.partitionBy("engine_lifecycle_id", "sensor", "stretch")
    stuck = (
        stretches.withColumn("length", F.count("*").over(stretch))
        # The first value of a stretch was still a real measurement. The repeats are not.
        .where((F.col("length") >= limits.stuck_after_flights) & (F.col("changed") == 0))
        .select(*KEY, "sensor", F.lit("stuck").alias("reason"))
    )
    return dropout.unionByName(stuck)


def update_flags(spark: SparkSession, layout: Layout, limits: Limits, *dates: str) -> None:
    """Find the flags again for every engine life that received a reading on these dates."""
    readings = spark.table(layout.table("silver", "sensor_readings"))
    bronze = spark.table(layout.table("bronze", "bronze_sensor_readings"))
    arrived = bronze.where(F.col("arrival_date").cast("string").isin(*dates))
    touched = (
        arrived.select(F.get_json_object("raw", "$.engine_lifecycle_id").alias(KEY[0]))
        .where(F.col(KEY[0]).isNotNull())
        .distinct()
    )
    mine = _with_model(spark, layout, readings.join(touched, KEY[0], "left_semi"))
    found = find_flags(mine, limits).withColumn("keep", F.lit(True))
    flags = spark.table(layout.table("silver", "sensor_flags"))
    # A late reading can end a stretch, so a flag can also turn out to be wrong and has to go.
    outdated = (
        flags.join(touched, KEY[0], "left_semi")
        .join(found, [*KEY, "sensor", "reason"], "left_anti")
        .withColumn("keep", F.lit(False))
    )
    found.unionByName(outdated).createOrReplaceTempView("judged_flags")
    spark.sql(
        f"""
        MERGE INTO {layout.table("silver", "sensor_flags")} t
        USING judged_flags s
        ON t.engine_lifecycle_id = s.engine_lifecycle_id AND t.cycle = s.cycle
          AND t.sensor = s.sensor AND t.reason = s.reason
        WHEN MATCHED AND NOT s.keep THEN DELETE
        WHEN NOT MATCHED AND s.keep THEN
          INSERT (engine_lifecycle_id, cycle, sensor, reason)
          VALUES (s.engine_lifecycle_id, s.cycle, s.sensor, s.reason)
        """
    )


def check_sensors(spark: SparkSession, layout: Layout, date: str, limits: Limits) -> list[Result]:
    """Report untrusted sensors among the readings that first arrived on this date.

    Only looks at what had arrived by then. A stretch that becomes suspicious next week is reported
    next week, so checking an old day again gives the same answer as the first time.
    """
    today = _first_seen_on(spark, layout, date)
    checked = today.count()
    lives = today.select(KEY[0]).distinct()
    known = _known_by(spark, layout, date).join(lives, KEY[0], "left_semi")
    flags = find_flags(_with_model(spark, layout, known), limits)
    found = {
        r["reason"]: r
        for r in flags.join(today.select(*KEY), KEY, "left_semi")
        .groupBy("reason")
        .agg(
            F.countDistinct(*KEY).alias("rows"),
            F.sort_array(F.collect_set("sensor")).alias("sensors"),
        )
        .collect()
    }
    results = []
    for reason, text in (("dropout", "readings with an empty"), ("stuck", "readings from a stuck")):
        hit = found.get(reason)
        rows = hit["rows"] if hit else 0
        details = f"{rows} {text} sensor" + (f": {', '.join(hit['sensors'])}" if hit else "")
        results.append(Result(f"sensor_{reason}", "all", "warn", rows == 0, checked, rows, details))
    return results


# --- Problems that stop the pipeline ----------------------------------------------------------


def check_aircraft(spark: SparkSession, layout: Layout, date: str) -> list[Result]:
    """Readings from an aircraft or engine that the asset table doesn't know.

    The checks below work per base. A reading without a base would silently be left out of them, and
    "nothing was checked" must never look like "nothing is wrong".
    """
    assets = spark.table(layout.table("silver", "assets")).withColumnRenamed(
        "engine_lifecycle_id", "expected_lifecycle_id"
    )
    same_engine = F.col("expected_lifecycle_id").eqNullSafe(F.col("engine_lifecycle_id"))
    row = (
        with_assets(_first_seen_on(spark, layout, date), assets, ["expected_lifecycle_id"])
        .agg(F.count("*").alias("rows"), F.count_if(~same_engine).alias("unknown"))
        .first()
    )
    details = f"{row['unknown']} readings from an unknown aircraft or engine"
    ok = row["unknown"] == 0
    return [Result("unknown_aircraft", "all", "stop", ok, row["rows"], row["unknown"], details)]


def check_units(spark: SparkSession, layout: Layout, date: str, limits: Limits) -> list[Result]:
    """Temperatures far from what the same engine model shows in the same flying condition."""
    assets = spark.table(layout.table("silver", "assets"))
    today = with_assets(_first_seen_on(spark, layout, date), assets, ["base", "engine_model"])
    nearest = F.array_min(
        F.array(
            *[
                F.struct(F.abs(F.col("setting_1") - a).alias("gap"), F.lit(i).alias("regime"))
                for i, a in enumerate(ALTITUDES)
            ]
        )
    )["regime"]
    hot = sorted({sensor for _, _, sensor, _ in limits.healthy_temperatures})
    healthy = F.broadcast(
        spark.createDataFrame(
            list(limits.healthy_temperatures),
            "engine_model STRING, regime INT, sensor STRING, healthy DOUBLE",
        )
    )
    per_reading = (
        today.withColumn("regime", nearest)
        .select(*KEY, "base", "engine_model", "regime", *hot)
        .unpivot([*KEY, "base", "engine_model", "regime"], hot, "sensor", "value")
        .join(healthy, ["engine_model", "regime", "sensor"])
        .groupBy(*KEY, "base")
        .agg(F.avg(F.abs(F.col("value") / F.col("healthy") - 1)).alias("deviation"))
    )
    per_base = (
        per_reading.groupBy("base")
        .agg(
            F.count("*").alias("rows"),
            F.count_if(F.col("deviation") > limits.max_deviation).alias("bad"),
        )
        .orderBy("base")
        .collect()
    )
    return [
        Result(
            "unit_drift",
            row["base"],
            "stop",
            row["bad"] < limits.drift_min_share * row["rows"] or row["bad"] == 0,
            row["rows"],
            row["bad"],
            f"{row['bad']} of {row['rows']} readings have temperatures that don't fit rankine",
        )
        for row in per_base
    ]


def check_volume(spark: SparkSession, layout: Layout, date: str, limits: Limits) -> list[Result]:
    """Compare each base's readings per available aircraft with the days before."""
    before = limits.volume_days_before
    day = F.lit(date).cast("date")
    dates = spark.range(before + 1).select(F.date_sub(day, F.col("id").cast("int")).alias("date"))
    assets = spark.table(layout.table("silver", "assets")).alias("a")
    noon = F.col("date").cast("timestamp") + F.expr("INTERVAL 12 HOURS")
    based = (
        dates.join(
            assets,
            (noon >= F.col("a.valid_from"))
            & (F.col("a.valid_to").isNull() | (noon < F.col("a.valid_to"))),
        )
        # An aircraft without an engine is in the hangar.
        .where("a.engine_lifecycle_id IS NOT NULL")
        .select("date", "a.aircraft_id", "a.base", "a.engine_lifecycle_id", "a.engine_install_time")
        # Before its engine was installed there is no data about an aircraft at all.
        .where(F.col("engine_install_time") <= noon)
    )
    failures = (
        spark.table(layout.table("silver", "maintenance_events"))
        .where("event_type = 'failure'")
        .select("engine_lifecycle_id", F.to_date("event_time").alias("failed_on"))
    )
    # A failed aircraft keeps its broken engine until the repair starts, but it doesn't fly.
    available = (
        based.join(failures, "engine_lifecycle_id", "left")
        .where("failed_on IS NULL OR failed_on > date")
        .select("date", "aircraft_id", "base")
    )
    flown = _known_by(spark, layout, date).select(
        F.to_date("event_time").alias("date"), "aircraft_id"
    )
    per_day = (
        available.join(
            flown.groupBy("date", "aircraft_id").agg(F.count("*").alias("flights")),
            ["date", "aircraft_id"],
            "left",
        )
        .groupBy("base", "date")
        .agg(
            F.count("*").alias("aircraft"), F.sum(F.coalesce("flights", F.lit(0))).alias("flights")
        )
    )
    rows = (
        per_day.groupBy("base")
        .agg(
            F.sum(F.when(F.col("date") == day, F.col("flights"))).alias("today"),
            F.sum(F.when(F.col("date") == day, F.col("aircraft"))).alias("aircraft"),
            F.sum(F.when(F.col("date") < day, F.col("flights"))).alias("past_flights"),
            F.sum(F.when(F.col("date") < day, F.col("aircraft"))).alias("past_aircraft"),
        )
        .orderBy("base")
        .collect()
    )
    results = []
    for row in rows:
        if not row["past_aircraft"] or not row["aircraft"]:
            continue
        expected = row["past_flights"] / row["past_aircraft"] * row["aircraft"]
        ok = row["today"] >= limits.volume_min_share * expected
        missing = 0 if ok else max(round(expected - row["today"]), 0)
        details = f"{row['today']} readings, about {expected:.0f} expected"
        results.append(Result("volume", row["base"], "stop", ok, row["today"], missing, details))
    return results


# --- Running them all -------------------------------------------------------------------------


def evaluate(spark: SparkSession, layout: Layout, date: str, limits: Limits) -> list[Result]:
    """Run every check for one arrival date. Only looks, changes nothing."""
    return [
        *check_rows(spark, layout, date),
        *check_sensors(spark, layout, date, limits),
        *check_aircraft(spark, layout, date),
        *check_units(spark, layout, date, limits),
        *check_volume(spark, layout, date, limits),
    ]


def run_checks(spark: SparkSession, layout: Layout, date: str, limits: Limits) -> list[Result]:
    """Run every check for one arrival date and replace that date's rows in dq_results."""
    create_tables(spark, layout)
    update_flags(spark, layout, limits, date)
    results = evaluate(spark, layout, date, limits)
    rows = [tuple(vars(result).values()) for result in results]
    names = ", ".join(part for part in RESULT_SCHEMA.split(", ")[1:])
    table = spark.createDataFrame(rows, names).select(
        F.lit(date).cast("date").alias("arrival_date"), "*"
    )
    table.write.format("delta").mode("overwrite").option(
        "replaceWhere", f"arrival_date = DATE'{date}'"
    ).saveAsTable(layout.table("silver", "dq_results"))
    return results
