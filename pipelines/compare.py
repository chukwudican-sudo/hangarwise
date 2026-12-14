"""Prove that Databricks and a local run give the same tables, from bronze to gold.

  python -m pipelines.compare --run backtest_seed1 --days 7

Runs the same simulated days locally, then compares a checksum over every value of every table. The
two places use different file readers and different Spark versions, so this is worth checking.
"""

import argparse
import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

from pyspark.sql import SparkSession

from pipelines.daily import Period, run_days
from pipelines.gold import load_reference
from pipelines.layout import Layout, databricks_layout
from pipelines.local_spark import local_spark
from pipelines.workspace import REPO, owner_client, read_env, run_sql
from quality.limits import load_limits
from simulator.config import load_config
from simulator.publish import landing_files

TABLES = {
    "bronze": ["bronze_sensor_readings", "bronze_asset_events", "bronze_maintenance_events"],
    "silver": [
        "sensor_readings",
        "quarantine",
        "assets",
        "maintenance_events",
        "sensor_flags",
        "dq_results",
    ],
    "gold": [
        "engine_features",
        "decision_snapshot",
        "fact_engine_cycle",
        "fact_maintenance_event",
        "fact_aircraft_day",
        "fact_dq_check",
        "dim_engine",
        "dim_base",
        "dim_date",
    ],
}


def checksum_query(table: str, columns: list[str]) -> str:
    """Row count and a sum of row hashes. The sum doesn't depend on the order of the rows."""
    names = ", ".join(f"`{name}`" for name in sorted(columns))
    return f"SELECT count(*), sum(CAST(xxhash64({names}) AS DECIMAL(38, 0))) FROM {table}"


def run_locally(spark: SparkSession, folder: Path, work: Path, days: int) -> Layout:
    config = load_config()
    layout = Layout(None, "compare_", str(work / "landing"), str(work / "checkpoints"))
    for path in landing_files(folder, config.start_date, days):
        goal = work / "landing" / path.relative_to(folder / "landing")
        goal.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, goal)
    (work / "landing" / "corrections").mkdir(exist_ok=True)
    for layer in TABLES:
        spark.sql(f"CREATE SCHEMA {layout.schema(layer)}")
    dates = [str(config.start_date + timedelta(days=n)) for n in range(days)]
    period = Period(str(config.start_date), config.days)
    run_days(spark, layout, period, load_limits(), load_reference(), *dates)
    return layout


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare Databricks with a local run")
    parser.add_argument("--run", default="backtest_seed1")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--target", choices=["dev", "prod"], default="dev")
    args = parser.parse_args()

    client = owner_client(read_env())
    warehouse = next(iter(client.warehouses.list())).id
    there = databricks_layout(args.target, args.run)
    same = True
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        spark = local_spark(work / "spark", "assetiq-compare")
        spark.sparkContext.setLogLevel("ERROR")
        here = run_locally(spark, REPO / "data" / "sim" / args.run, work, args.days)
        for layer, names in TABLES.items():
            for name in names:
                columns = spark.table(here.table(layer, name)).columns
                local = spark.sql(checksum_query(here.table(layer, name), columns)).first()
                remote = run_sql(
                    client, warehouse, checksum_query(there.table(layer, name), columns)
                )[0]
                equal = [str(value) for value in local] == [str(value) for value in remote]
                same &= equal
                verdict = "same" if equal else f"DIFFERENT: here {tuple(local)}, there {remote}"
                print(f"{layer}.{name:26} {local[0]:>8,} rows  {verdict}", flush=True)
        spark.stop()
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
