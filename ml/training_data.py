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
from simulator.policies import no_maintenance
from simulator.publish import Target, send_table
from simulator.run import Inputs, load_inputs, run_simulation
from simulator.source import REPO

OUTPUT = REPO / "data" / "ml" / "training_features.parquet"
COLUMNS = [
    "engine_lifecycle_id",
    "source_engine",
    "engine_model",
    "partition",
    "cycle",
    "regime",
    *FEATURES,
]
# Two simulated fleets. Their seeds are used for nothing else.
CALIBRATION_SEEDS = (301, 302)


def add_features(spark: SparkSession, readings: pd.DataFrame, levels: list[tuple]) -> DataFrame:
    """readings: labels.training_readings. Adds the features and the true remaining life."""
    table = spark.createDataFrame(readings.drop(columns=["event_time"]))
    features = make_features(table, None, levels, ["partition"])
    life = table.groupBy("engine_lifecycle_id").agg(F.max("cycle").alias("life"))
    return features.join(life, "engine_lifecycle_id").select(
        *[c for c in COLUMNS if c != "source_engine"],
        (F.col("life") - F.col("cycle")).cast("int").alias("rul"),
    )


def fleet_features(
    spark: SparkSession, inputs: Inputs, levels: list[tuple], partition: str, seed: int
) -> pd.DataFrame:
    """One partition's engines, flown as a simulated fleet until they fail, with their true RUL."""
    fleet = run_simulation(inputs, load_config(), seed, partition, no_maintenance, {})
    flights = pd.concat([fleet.history, fleet.clean], ignore_index=True)
    aircraft = fleet.world.aircraft.set_index("aircraft_id")
    flights["engine_model"] = flights["aircraft_id"].map(aircraft["engine_model"])
    table = spark.createDataFrame(flights.drop(columns=["event_time"]))
    made = make_features(table, None, levels, []).toPandas()
    truth = fleet.world.truth.set_index("engine_lifecycle_id")
    life = made["engine_lifecycle_id"]
    made["rul"] = life.map(truth["failure_cycle"]) - made["cycle"]
    number = truth["unit"].astype(str).str.zfill(3)
    made["source_engine"] = life.map("HIST-" + truth["subset"] + "-" + number)
    made["engine_lifecycle_id"] = f"CAL{seed}-" + life
    return made.assign(partition=partition)


def calibration_fleet(spark: SparkSession, inputs: Inputs, levels: list[tuple]) -> pd.DataFrame:
    """Validation engines, flown as simulated fleets until they fail.

    The fleet's sensors are noisier than NASA's records. A range that is right on the clean records
    is a little too narrow on the fleet, so it is calibrated on engines that look like the fleet.
    """
    fleets = [fleet_features(spark, inputs, levels, "validation", s) for s in CALIBRATION_SEEDS]
    return pd.concat(fleets, ignore_index=True).assign(partition="calibration")


def main() -> None:
    parser = argparse.ArgumentParser(description="Make the training table")
    parser.add_argument("--publish", action="store_true", help="also send it to Databricks (dev)")
    args = parser.parse_args()
    inputs, levels = load_inputs(), list(load_reference().levels)
    readings = training_readings(load_config(), inputs.engines, inputs.partitions)
    with tempfile.TemporaryDirectory() as work:
        spark = local_spark(Path(work), "assetiq-training-data", cores=4, memory="3g")
        spark.sparkContext.setLogLevel("ERROR")
        records = add_features(spark, readings, levels).toPandas()
        records["source_engine"] = records["engine_lifecycle_id"]
        fleets = calibration_fleet(spark, inputs, levels)
        spark.stop()
    table = pd.concat([records, fleets], ignore_index=True)[[*COLUMNS, "rul"]]
    allowed = set(records.loc[records["partition"] == "validation", "source_engine"])
    if not set(fleets["source_engine"]) <= allowed:
        raise AssertionError("A calibration engine doesn't come from the validation partition")
    table = table.astype({"cycle": "int32", "rul": "int32", "regime": "int32"})
    table = table.sort_values(["partition", "engine_lifecycle_id", "cycle"], ignore_index=True)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    table.to_parquet(OUTPUT, index=False)
    print(f"wrote {OUTPUT.relative_to(REPO)}")
    for partition, part in table.groupby("partition"):
        lives = part["engine_lifecycle_id"].nunique()
        sources = part["source_engine"].nunique()
        print(f"  {partition:12} {len(part):>8,} flights, {lives} lives of {sources} NASA engines")
    if args.publish:
        client = owner_client(read_env())
        target = Target(client, next(iter(client.warehouses.list())).id, "dev_")
        send_table(target, "labels", "training_features", table)
        print(f"sent to {target.schema('labels')}.training_features")


if __name__ == "__main__":
    main()
