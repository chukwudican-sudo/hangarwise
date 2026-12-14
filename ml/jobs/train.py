"""Databricks job: retrain as of one simulated date, and promote the new model only if it is better.

Runs as the trainer login, the only one besides the backtest that can read the labels.
"""

import argparse
import sys
from pathlib import Path

# The job starts as a single file, so tell Python where the project's packages are.
sys.path.insert(0, str(Path(sys.argv[0]).resolve().parents[2]))

import mlflow  # noqa: E402
import pandas as pd  # noqa: E402
from pyspark.sql import SparkSession  # noqa: E402
from pyspark.sql import functions as F  # noqa: E402

from ml.drift import drift_report  # noqa: E402
from ml.registry import Registry  # noqa: E402
from ml.train import train_and_log, with_fleet_failures  # noqa: E402
from pipelines.layout import databricks_layout  # noqa: E402


def observed_failures(events: pd.DataFrame) -> pd.DataFrame:
    """Engine lives that have ended, from the maintenance events, with the date they were known.

    Same rules as simulator.labels.observed_failures: usable from the day after, and an engine that
    was swapped early is marked as never having shown its failure point.
    """
    failed = events["event_type"] == "failure"
    swapped = (events["event_type"] == "swap_started") & (events["reason"] == "planned")
    ended = events[failed | swapped]
    known = pd.to_datetime(ended["event_time"]).dt.normalize() + pd.Timedelta(days=1)
    return pd.DataFrame(
        {
            "engine_lifecycle_id": ended["engine_lifecycle_id"],
            "known_date": known.dt.date,
            "cycles": ended["cycles"],
            "failed": ended["event_type"] == "failure",
            "right_censored": ended["event_type"] != "failure",
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=["dev", "prod"], required=True)
    parser.add_argument("--date", required=True, help="simulated date, yyyy-MM-dd")
    args = parser.parse_args()

    spark = SparkSession.builder.getOrCreate()
    layout = databricks_layout(args.target, "")
    labels, features = (
        layout.table("labels", "training_features"),
        layout.table("gold", "engine_features"),
    )
    events = layout.table("gold", "fact_maintenance_event")

    def version(table: str) -> str:
        return str(spark.sql(f"DESCRIBE HISTORY {table} LIMIT 1").first()["version"])

    # Only flights that had arrived by this date. The fleet table may already know more.
    fleet = spark.table(features).where(F.col("first_arrival_date") <= args.date)
    ended = (
        spark.table(events)
        .where(F.col("event_time") < F.lit(args.date).cast("timestamp"))
        .join(
            spark.table(layout.table("gold", "dim_engine")).select(
                "engine_key", "engine_lifecycle_id"
            ),
            "engine_key",
        )
    )
    training = spark.table(labels).toPandas()
    observed = observed_failures(ended.toPandas())
    wanted = observed.loc[observed["failed"], "engine_lifecycle_id"].tolist()
    data = with_fleet_failures(
        training,
        fleet.where(F.col("engine_lifecycle_id").isin(wanted)).toPandas(),
        observed,
        args.date,
    )

    mlflow.set_registry_uri("databricks-uc")
    # A shared folder, because a login that isn't a person has no home folder.
    mlflow.set_experiment(f"/Shared/assetiq_rul_{args.target}")
    name = layout.table("ml", "rul_model")
    sources = {
        "simulated_date": args.date,
        "labels_version": version(labels),
        "features_version": version(features),
        "events_version": version(events),
    }
    model, number, run_id = train_and_log(data, sources, name)
    verdict = Registry(name).decide(number, model, data.train, data.calibration)
    print(
        f"{args.date}: version {number}, {data.fleet_engines} failed fleet engines added. "
        f"{'PROMOTED' if verdict.promote else 'Not promoted'}: {verdict.reason}"
    )

    recent = fleet.where(F.col("event_time") >= F.date_sub(F.lit(args.date).cast("date"), 7))
    drift = drift_report(training[training["partition"] == "train"], recent.toPandas())
    table = spark.createDataFrame(drift).select(
        F.lit(args.date).cast("date").alias("simulated_date"), "*"
    )
    target = layout.table("ml", "drift")
    if spark.catalog.tableExists(target):
        table.write.mode("overwrite").option(
            "replaceWhere", f"simulated_date = DATE'{args.date}'"
        ).saveAsTable(target)
    else:
        table.write.saveAsTable(target)
    changed = drift[drift["verdict"] == "changed"]["feature"].tolist()
    print(f"drift: {len(changed)} of {len(drift)} features changed {changed[:5]}")


if __name__ == "__main__":
    main()
