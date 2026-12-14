"""Make the training table: features of NASA's train and validation engines, with their true RUL.

  python -m ml.training_data                writes data/ml/training_features.parquet
  python -m ml.training_data --publish      also sends it to Databricks

Uses the same feature code as the fleet, so the model sees the same kind of numbers in training and
in production. The backtest engines are not in here, and neither are NASA's official test engines.
"""

import argparse
import tempfile
from pathlib import Path

import pandas as pd
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from pipelines.features import FEATURES, make_features
from pipelines.gold import load_reference
from pipelines.local_spark import local_spark
from pipelines.workspace import owner_client, read_env
from simulator.config import load_config
from simulator.labels import training_readings
from simulator.publish import Target, send_table
from simulator.run import load_inputs
from simulator.source import REPO

OUTPUT = REPO / "data" / "ml" / "training_features.parquet"
COLUMNS = ["engine_lifecycle_id", "engine_model", "partition", "cycle", "regime", *FEATURES]


def add_features(spark: SparkSession, readings: pd.DataFrame, levels: list[tuple]) -> DataFrame:
    """readings: labels.training_readings. Adds the features and the true remaining life."""
    table = spark.createDataFrame(readings.drop(columns=["event_time"]))
    features = make_features(table, None, levels, ["partition"])
    life = table.groupBy("engine_lifecycle_id").agg(F.max("cycle").alias("life"))
    return features.join(life, "engine_lifecycle_id").select(
        *COLUMNS, (F.col("life") - F.col("cycle")).cast("int").alias("rul")
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Make the training table")
    parser.add_argument("--publish", action="store_true", help="also send it to Databricks (dev)")
    args = parser.parse_args()
    inputs, config = load_inputs(), load_config()
    readings = training_readings(config, inputs.engines, inputs.partitions)
    with tempfile.TemporaryDirectory() as work:
        spark = local_spark(Path(work), "assetiq-training-data", cores=4)
        spark.sparkContext.setLogLevel("ERROR")
        table = add_features(spark, readings, list(load_reference().levels)).toPandas()
        spark.stop()
    table = table.sort_values(["engine_lifecycle_id", "cycle"], ignore_index=True)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    table.to_parquet(OUTPUT, index=False)
    engines = table.groupby("partition")["engine_lifecycle_id"].nunique().to_dict()
    print(f"wrote {OUTPUT.relative_to(REPO)}: {len(table):,} flights of {engines} engines")
    if args.publish:
        client = owner_client(read_env())
        target = Target(client, next(iter(client.warehouses.list())).id, "dev_")
        send_table(target, "labels", "training_features", table)
        print(f"sent to {target.schema('labels')}.training_features")


if __name__ == "__main__":
    main()
