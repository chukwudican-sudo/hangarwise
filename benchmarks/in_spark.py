"""Silver and the features in Spark, with the project's own functions, to compare with pandas.

  python -m benchmarks.in_spark <fleet folder> <output folder>

The rules come straight from the pipeline: parse, choose, find_flags and make_features. Two things
are simpler than in production, the same for both versions: files are read in one go instead of as a
stream, and results are written as Parquet instead of merged into Delta tables.
"""

import json
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from pipelines.bronze import READING_COLUMNS, READING_FEEDS, SENSORS, parse
from pipelines.features import make_features
from pipelines.local_spark import local_spark
from pipelines.silver_readings import choose, parse_readings
from quality.checks import find_flags
from quality.limits import load_limits

KEY = ["engine_lifecycle_id", "cycle"]
CORES, MEMORY = 4, "4g"
# Pieces of work per shuffle. Spark joins small ones together by itself.
PIECES = 16


def run(
    spark: SparkSession,
    folder: Path,
    output: Path,
    start: str,
    lively: set[tuple[str, str]],
    stuck_after: int,
    levels: list[tuple],
) -> dict[str, float]:
    """The whole way from landing files to features. Returns the seconds per step."""
    clock = [time.perf_counter()]
    bronze = None
    for feed in READING_FEEDS:
        if not (folder / feed).exists():
            continue
        lines = (
            spark.read.option("recursiveFileLookup", "true")
            .text(str(folder / feed))
            .select(F.col("value").alias("raw"), F.col("_metadata.file_path").alias("file_path"))
        )
        part = parse(lines, feed, READING_COLUMNS, start)
        bronze = part if bronze is None else bronze.unionByName(part)
    versions = choose(parse_readings(bronze).where("readable"))
    versions.select(
        *READING_COLUMNS,
        "arrival_time",
        "source_file",
        "reason",
        "kept_file",
        # Only rows that aren't used need their original text.
        F.when(F.col("reason").isNotNull(), F.col("raw")).alias("raw"),
    ).write.parquet(str(output / "judged.parquet"))
    clock.append(time.perf_counter())

    engines = spark.read.parquet(str(folder / "engines.parquet"))
    readings = (
        spark.read.parquet(str(output / "judged.parquet"))
        .where("reason IS NULL")
        .select(*KEY, "setting_1", *SENSORS)
        .join(F.broadcast(engines), "engine_lifecycle_id")
    )
    limits = replace(
        load_limits(), lively_sensors=tuple(sorted(lively)), stuck_after_flights=stuck_after
    )
    find_flags(readings, limits).write.parquet(str(output / "flags.parquet"))
    clock.append(time.perf_counter())

    flags = spark.read.parquet(str(output / "flags.parquet"))
    make_features(readings, flags, levels, []).write.parquet(str(output / "features.parquet"))
    clock.append(time.perf_counter())
    return dict(zip(("readings", "flags", "features"), np.diff(clock).tolist(), strict=True))


if __name__ == "__main__":
    from benchmarks.settings import load_settings

    began = time.perf_counter()
    session = local_spark(Path(sys.argv[2]), "assetiq-benchmark", CORES, MEMORY)
    session.conf.set("spark.sql.shuffle.partitions", PIECES)
    session.sparkContext.setLogLevel("ERROR")
    started = time.perf_counter() - began
    steps = run(session, Path(sys.argv[1]), Path(sys.argv[2]), *load_settings())
    print(json.dumps({"start": started, **steps}))
