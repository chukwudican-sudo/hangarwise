"""Health features: what the model sees about an engine after a flight.

The same function makes the features of the simulated fleet and of NASA's training engines. So the
model is trained on exactly the kind of numbers it later gets for scoring.

Two steps:
  1. Compare every sensor with a healthy train engine in the same flying condition. A value of 2
     means "two normal variations above healthy". Without this, altitude would hide the wear.
  2. Summarise the last 5 and 20 flights: level, spread and trend.

Windows only look back. A feature that used the next flight would be a leak from the future.
"""

import csv
from pathlib import Path

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

CONFIG = Path(__file__).resolve().parents[1] / "config"
KEY = ["engine_lifecycle_id", "cycle"]

# Sensors that keep changing on a healthy engine of every model. The other seven sit still for most
# of an engine's life (see docs/data-profile.md), so they say little about wear.
FEATURE_SENSORS = [f"sensor_{n:02d}" for n in (2, 3, 4, 7, 8, 9, 11, 12, 13, 14, 15, 17, 20, 21)]
SHORT, LONG = 5, 20
# The six flying conditions, told apart by altitude in thousands of feet (setting_1).
ALTITUDES = [0.0, 10.0, 20.0, 25.0, 35.0, 42.0]

FEATURES = [
    f"{sensor}_{kind}"
    for sensor in FEATURE_SENSORS
    for kind in ("z", f"mean_{SHORT}", f"mean_{LONG}", f"sd_{LONG}", f"slope_{LONG}")
]


def healthy_levels(models: dict[str, str]) -> list[tuple[str, int, str, float, float]]:
    """Healthy average and normal variation, learned from train engines only.

    models: NASA subset -> engine model, from config/simulation.yaml.
    """
    with (CONFIG / "sensor_stats.csv").open() as file:
        return [
            (
                models[row["subset"]],
                int(row["regime"]),
                row["sensor"],
                float(row["mean"]),
                float(row["within_sd"]),
            )
            for row in csv.DictReader(file)
            if row["sensor"] in FEATURE_SENSORS
        ]


def regime_of(setting_1):
    """Number of the flying condition, 0 to 5: the one with the nearest altitude."""
    distances = [
        F.struct(F.abs(setting_1 - altitude).alias("gap"), F.lit(number).alias("regime"))
        for number, altitude in enumerate(ALTITUDES)
    ]
    return F.array_min(F.array(*distances))["regime"]


def _normalised(readings: DataFrame, levels: list[tuple]) -> DataFrame:
    """Add <sensor>_z for every feature sensor."""
    spark = readings.sparkSession
    table = spark.createDataFrame(
        levels, "engine_model STRING, regime INT, sensor STRING, healthy DOUBLE, spread DOUBLE"
    )
    # One row per engine model and condition, so a single small join is enough.
    wide = (
        table.groupBy("engine_model", "regime")
        .pivot("sensor", FEATURE_SENSORS)
        .agg(F.first("healthy").alias("healthy"), F.first("spread").alias("spread"))
    )
    joined = readings.withColumn("regime", regime_of(F.col("setting_1"))).join(
        F.broadcast(wide), ["engine_model", "regime"], "left"
    )

    def difference(sensor: str):
        spread = F.nullif(F.col(f"{sensor}_spread"), F.lit(0.0))
        return (F.col(sensor) - F.col(f"{sensor}_healthy")) / spread

    return joined.withColumns({f"{s}_z": difference(s) for s in FEATURE_SENSORS})


def make_features(
    readings: DataFrame, flags: DataFrame | None, levels: list[tuple], keep: list[str]
) -> DataFrame:
    """One row of features per flight.

    readings: engine_lifecycle_id, cycle, engine_model, setting_1 and the sensors.
    flags: values that can't be trusted (engine_lifecycle_id, cycle, sensor), or None.
    keep: other columns of readings to pass through.
    """
    if flags is None:
        masked = readings.withColumn("bad", F.array().cast("array<string>"))
    else:
        per_flight = flags.groupBy(*KEY).agg(F.collect_set("sensor").alias("bad"))
        masked = readings.join(per_flight, KEY, "left").withColumn(
            "bad", F.coalesce("bad", F.array().cast("array<string>"))
        )
    masked = masked.withColumns(
        {s: F.when(~F.array_contains("bad", s), F.col(s)) for s in FEATURE_SENSORS}
    ).withColumn(
        "bad_count",
        F.size(F.array_intersect("bad", F.array(*[F.lit(s) for s in FEATURE_SENSORS]))),
    )

    life = Window.partitionBy("engine_lifecycle_id").orderBy("cycle")
    # By cycle number, not by row. If a flight is missing, the window still covers 20 flights.
    short, long = life.rangeBetween(-(SHORT - 1), 0), life.rangeBetween(-(LONG - 1), 0)
    columns = {}
    for sensor in FEATURE_SENSORS:
        z = F.col(f"{sensor}_z")
        columns[f"{sensor}_mean_{SHORT}"] = F.avg(z).over(short)
        columns[f"{sensor}_mean_{LONG}"] = F.avg(z).over(long)
        columns[f"{sensor}_sd_{LONG}"] = F.stddev_samp(z).over(long)
        columns[f"{sensor}_slope_{LONG}"] = F.regr_slope(z, F.col("cycle")).over(long)
    columns["masked_values"] = F.sum("bad_count").over(long).cast("int")
    table = _normalised(masked, levels).withColumns(columns)
    # Six decimals are far below sensor noise. Without rounding, the last digit can differ between
    # two Spark versions, and then no two runs would ever be exactly equal.
    rounded = [F.round(name, 6).alias(name) for name in FEATURES]
    return table.select(*KEY, "engine_model", *keep, "regime", *rounded, "masked_values")
