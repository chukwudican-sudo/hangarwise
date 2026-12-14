"""Spark + Delta Lake session for running the pipeline without Databricks.

This is the project's main fallback: every job can run and be tested on a laptop or in CI.
"""

import os
import platform
import subprocess
import sys
import time
from pathlib import Path

from delta import configure_spark_with_delta_pip
from pyspark.sql import SparkSession

JAVA_VERSION = "17"


def use_java_17() -> None:
    """Point JAVA_HOME at Java 17 on macOS.

    Why: Databricks serverless runs Java 17, and a Mac's default Java is often newer. Spark picks up
    whatever JAVA_HOME says, so without this, local results could come from a different Java.
    On Linux (CI), the workflow sets JAVA_HOME itself.
    """
    if platform.system() == "Darwin":
        found = subprocess.run(
            ["/usr/libexec/java_home", "-v", JAVA_VERSION],
            capture_output=True,
            text=True,
            check=True,
        )
        os.environ["JAVA_HOME"] = found.stdout.strip()


def use_this_python() -> None:
    """Make Spark's worker processes use the same Python as this program.

    Why: Spark otherwise runs whatever "python3" comes first on the PATH, and it refuses to work
    when that is a different version from the one that started it.
    """
    os.environ["PYSPARK_PYTHON"] = sys.executable
    os.environ["PYSPARK_DRIVER_PYTHON"] = sys.executable


def use_utc() -> None:
    """Run this program in UTC, like Databricks does.

    Why: Spark stores times in UTC, but converts them to the computer's own timezone when they are
    handed to Python. The same code would then give other times in Toronto than in the cloud.
    """
    os.environ["TZ"] = "UTC"
    time.tzset()


def local_spark(
    work_dir: Path, app_name: str = "assetiq-local", cores: int = 2, memory: str = "2g"
) -> SparkSession:
    """Start a local Spark session with Delta Lake, keeping all its files under work_dir."""
    use_java_17()
    use_this_python()
    use_utc()
    builder = (
        SparkSession.builder.appName(app_name)
        .master(f"local[{cores}]")
        .config("spark.driver.memory", memory)
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config(
            "spark.sql.catalog.spark_catalog",
            "org.apache.spark.sql.delta.catalog.DeltaCatalog",
        )
        .config("spark.sql.warehouse.dir", str(work_dir / "warehouse"))
        # Timestamps must mean the same thing on every machine.
        .config("spark.sql.session.timeZone", "UTC")
        # The default of 200 is for clusters and makes tiny local tests very slow.
        .config("spark.sql.shuffle.partitions", "2")
        .config("spark.default.parallelism", "2")
        # Delta's own bookkeeping is split into 50 tasks by default, for the same reason.
        .config("spark.databricks.delta.snapshotPartitions", "1")
        # Local only: no web page, and no listening on the network.
        .config("spark.ui.enabled", "false")
        .config("spark.driver.bindAddress", "127.0.0.1")
        .config("spark.driver.host", "127.0.0.1")
    )
    return configure_spark_with_delta_pip(builder).getOrCreate()
