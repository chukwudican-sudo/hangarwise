"""Try to read a table and report what happened. Run under different logins to test permissions."""

import argparse
import json

from pyspark.sql import SparkSession

parser = argparse.ArgumentParser()
parser.add_argument("--table", required=True)
args = parser.parse_args()

spark = SparkSession.builder.getOrCreate()
result = {"user": spark.sql("SELECT current_user()").first()[0]}
try:
    result["rows"] = spark.table(args.table).count()
    result["allowed"] = True
except Exception as error:
    # Being refused is an expected answer here, so report it instead of crashing.
    result["allowed"] = False
    result["error"] = str(error).splitlines()[0][:300]

print("RESULT " + json.dumps(result))
