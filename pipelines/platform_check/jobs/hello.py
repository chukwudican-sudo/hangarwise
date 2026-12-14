"""Smallest useful job: prove that Spark starts, and report which versions we were given."""

import json
import platform
from importlib.metadata import PackageNotFoundError, version

import pyspark
from pyspark.sql import SparkSession

spark = SparkSession.builder.getOrCreate()
rows = spark.range(1000).count()

try:
    connect = version("databricks-connect")
except PackageNotFoundError:
    connect = "not listed"

# Every check job prints one RESULT line, which the checks read back from the job's output.
print(
    "RESULT "
    + json.dumps(
        {
            "python": platform.python_version(),
            # The engine is chosen by Databricks and upgraded without asking. Our environment
            # version only fixes the Python side.
            "spark_engine": spark.version,
            "pyspark_library": pyspark.__version__,
            "databricks_connect": connect,
            "rows": rows,
        }
    )
)
