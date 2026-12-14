"""Export a table as Parquet files. This is the fallback if Power BI can't connect directly."""

import argparse
import json

from pyspark.sql import SparkSession

parser = argparse.ArgumentParser()
parser.add_argument("--table", required=True)
parser.add_argument("--target", required=True)
args = parser.parse_args()

spark = SparkSession.builder.getOrCreate()
table = spark.table(args.table)
table.coalesce(1).write.mode("overwrite").parquet(args.target)

print("RESULT " + json.dumps({"rows": table.count()}))
