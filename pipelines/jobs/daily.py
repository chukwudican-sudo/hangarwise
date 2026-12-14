"""Databricks job: one simulated day from landing files to gold, stopping if it can't be trusted.

--date   the simulated day to process, or several separated by commas for a backfill
"""

import argparse
import sys
from pathlib import Path

# The job starts as a single file, so tell Python where the project's packages are.
sys.path.insert(0, str(Path(sys.argv[0]).resolve().parents[2]))

from pyspark.sql import SparkSession  # noqa: E402

from pipelines.daily import Period, run_days  # noqa: E402
from pipelines.gold import load_reference  # noqa: E402
from pipelines.layout import databricks_layout  # noqa: E402
from quality.limits import load_limits  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=["dev", "prod"], required=True)
    parser.add_argument("--run", required=True, help="simulated run in the landing volume")
    parser.add_argument("--start", required=True, help="first simulated day, yyyy-MM-dd")
    parser.add_argument("--days", type=int, default=90, help="length of the simulated period")
    parser.add_argument("--date", required=True)
    args = parser.parse_args()

    spark = SparkSession.builder.getOrCreate()
    user = spark.sql("SELECT current_user()").first()[0]
    if "@" in user:
        # The owner can read the truth tables. A pipeline that runs as the owner proves nothing.
        raise PermissionError("This job must run as the pipeline login, not as a person")

    layout, dates = databricks_layout(args.target, args.run), args.date.split(",")
    period = Period(args.start, args.days)
    run_days(spark, layout, period, load_limits(), load_reference(), *dates)
    print(f"{', '.join(dates)}: gold is up to date and the decisions are frozen")


if __name__ == "__main__":
    main()
