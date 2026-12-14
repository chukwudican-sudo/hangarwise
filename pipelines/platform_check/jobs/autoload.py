"""Load new JSON files from a volume into a Delta table with Auto Loader.

The checkpoint is Auto Loader's memory of which files it has already loaded. The checks run this
job several times, and cancel it once halfway, to prove that no file is loaded twice or skipped.
"""

import argparse
import json

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

parser = argparse.ArgumentParser()
parser.add_argument("--landing", required=True)
parser.add_argument("--checkpoint", required=True)
parser.add_argument("--table", required=True)
args = parser.parse_args()

spark = SparkSession.builder.getOrCreate()

stream = (
    spark.readStream.format("cloudFiles")
    .option("cloudFiles.format", "json")
    # One file per batch, so there is time to cancel the job between two batches.
    .option("cloudFiles.maxFilesPerTrigger", "1")
    # Columns we don't expect are kept here instead of breaking the job or disappearing.
    .option("rescuedDataColumn", "_rescued_data")
    .schema("engine_id STRING, cycle INT, temperature DOUBLE, event_time TIMESTAMP")
    .load(args.landing)
    .withColumn("source_file", F.col("_metadata.file_name"))
    .withColumn("arrival_time", F.current_timestamp())
)

query = (
    stream.writeStream.option("checkpointLocation", args.checkpoint)
    # Serverless can't run an endless stream. This loads everything that's waiting, then stops.
    .trigger(availableNow=True)
    .toTable(args.table)
)
query.awaitTermination()

print("RESULT " + json.dumps({"rows_in_table": spark.table(args.table).count()}))
