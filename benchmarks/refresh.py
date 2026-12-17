"""What does it save to process only the new day, instead of everything again?

  python -m benchmarks.refresh     writes docs/benchmarks/refresh.json

The simulated fleet of 240 aircraft, without data problems, on this computer with Spark and Delta.

  new day      the earlier days are already in the tables, and one day is added. Measured for three
               days in a row, at the end of each month
  everything   the tables are empty, and all days are processed in one go, as in a backfill

Both use the functions of the daily job, in the same order. Afterwards a checksum over every value
in every table must be equal, or there is no result.
"""

import json
import shutil
import sys
import time
from datetime import timedelta
from pathlib import Path

import numpy as np
from pyspark.sql import SparkSession

from benchmarks.measure import GB, measure
from benchmarks.results import WORK, context, save
from pipelines.bronze import load_bronze
from pipelines.compare import TABLES, checksum_query
from pipelines.daily import Period, update_silver
from pipelines.gold import Reference, load_reference, update_gold
from pipelines.layout import Layout
from pipelines.local_spark import local_spark, use_java_17
from pipelines.snapshots import take_snapshot
from quality.gate import check_gate
from quality.limits import Limits, load_limits
from simulator.config import load_config
from simulator.deliver import day_of
from simulator.policies import fixed_interval
from simulator.run import DEFAULT_INTERVAL, load_inputs, run_simulation, write_simulation
from simulator.source import REPO

NAME = "refresh"
# Days in the tables when the new day comes in, and days in a full refresh
SIZES = (30, 60, 90)
NEW_DAYS = 3
STEPS = ("bronze", "silver", "checks", "gold", "snapshots")


def simulated_fleet() -> Path:
    """Landing files of a whole run on validation engines, without any problems."""
    folder = WORK / "refresh_fleet"
    if not (folder / "manifest.json").exists():
        inputs = load_inputs()
        policy = fixed_interval(DEFAULT_INTERVAL)
        simulation = run_simulation(inputs, load_config(), 1, "validation", policy, {})
        write_simulation(folder, inputs, simulation, {"used_for": "benchmark"})
    return folder / "landing"


class Lake:
    """Empty tables that days can be added to, one by one or many at once."""

    def __init__(
        self, spark: SparkSession, source: Path, work: Path, limits: Limits, reference: Reference
    ):
        self.spark, self.source, self.work = spark, source, work
        self.limits, self.reference = limits, reference
        config = load_config()
        self.start, self.period = config.start_date, Period(str(config.start_date), config.days)
        self.layout = Layout(None, "bench_", str(work / "landing"), str(work / "checkpoints"))
        for feed in ("readings", "history", "corrections", "asset_events", "maintenance_events"):
            (work / "landing" / feed).mkdir(parents=True)
        for layer in TABLES:
            spark.sql(f"CREATE SCHEMA {self.layout.schema(layer)}")

    def _land(self, first: int, last: int) -> list[str]:
        """Copy the files of these days, counted from 1. Returns the dates."""
        dates = [self.start + timedelta(days=n - 1) for n in range(first, last + 1)]
        for path in sorted(self.source.rglob("*.json")):
            if day_of(path, self.start) in dates:
                goal = self.work / "landing" / path.relative_to(self.source)
                goal.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, goal)
        return [str(date) for date in dates]

    def add(self, first: int, last: int) -> dict[str, float]:
        """Process these days in one go. The same steps as pipelines.daily.run_days.

        Returns the seconds per step, without the time to deliver the files.
        """
        dates = self._land(first, last)
        spark, layout = self.spark, self.layout
        clock = [time.perf_counter()]
        load_bronze(spark, layout, self.period.start)
        clock.append(time.perf_counter())
        update_silver(spark, layout, *dates)
        clock.append(time.perf_counter())
        for date in dates:
            check_gate(spark, layout, date, self.limits)
        clock.append(time.perf_counter())
        update_gold(spark, layout, self.reference, self.period.start, self.period.days, *dates)
        clock.append(time.perf_counter())
        for date in dates:
            take_snapshot(spark, layout, self.reference, self.limits, date)
        clock.append(time.perf_counter())
        return dict(zip(STEPS, np.diff(clock).round(2).tolist(), strict=True))

    def checksums(self) -> dict[str, list[str]]:
        """Row count and checksum of every table."""
        found = {}
        for layer, names in TABLES.items():
            for name in names:
                table = self.layout.table(layer, name)
                row = self.spark.sql(checksum_query(table, self.spark.table(table).columns)).first()
                found[f"{layer}.{name}"] = [str(value) for value in row]
        return found


def day_by_day(lake: Lake, sizes: tuple[int, ...] = SIZES) -> dict:
    """Fill the tables, and measure the last three days before each size separately."""
    rows, done, checksums = [], 0, {}
    for size in sizes:
        before = size - NEW_DAYS
        lake.add(done + 1, before)
        for day in range(before + 1, size + 1):
            rows.append({"days": size, "day": day, "steps": lake.add(day, day)})
        checksums[str(size)] = lake.checksums()
        done = size
    return {"rows": rows, "checksums": checksums}


def everything(lake: Lake, size: int) -> dict:
    return {
        "rows": [{"days": size, "steps": lake.add(1, size)}],
        "checksums": {str(size): lake.checksums()},
    }


def differences(one: dict[str, list[str]], other: dict[str, list[str]]) -> list[str]:
    return sorted(name for name in one.keys() | other.keys() if one.get(name) != other.get(name))


def in_this_process(kind: str) -> dict:
    """kind: "day_by_day", or the number of days for a full refresh."""
    work = WORK / "refresh_work"
    if work.exists():
        shutil.rmtree(work)
    spark = local_spark(work / "spark", "assetiq-benchmark", cores=4, memory="3g")
    spark.sparkContext.setLogLevel("ERROR")
    lake = Lake(spark, simulated_fleet(), work, load_limits(), load_reference())
    return day_by_day(lake) if kind == "day_by_day" else everything(lake, int(kind))


def main() -> None:
    now = context("python -m benchmarks.refresh")
    simulated_fleet()
    use_java_17()
    results = {}
    for kind in ("day_by_day", *map(str, SIZES)):
        command = [sys.executable, "-m", "benchmarks.refresh", kind]
        outcome = measure(command, budget_bytes=6 * GB, limit_s=5_400, cwd=REPO)
        if outcome.outcome != "ok":
            raise RuntimeError(f"{kind}: {outcome.outcome} {outcome.details}")
        results[kind] = outcome.steps
        print(kind, round(outcome.seconds), "s", outcome.steps["rows"], flush=True)
    for size in map(str, SIZES):
        wrong = differences(
            results["day_by_day"]["checksums"][size], results[size]["checksums"][size]
        )
        if wrong:
            raise RuntimeError(f"After {size} days these tables aren't the same: {wrong}")
    shutil.rmtree(WORK / "refresh_work", ignore_errors=True)
    save(
        NAME,
        {
            "context": now,
            "tables_compared": len(results["day_by_day"]["checksums"][str(SIZES[0])]),
            "new_day": results["day_by_day"]["rows"],
            "everything": [row for size in SIZES for row in results[str(size)]["rows"]],
        },
    )


if __name__ == "__main__":
    if len(sys.argv) > 1:
        print(json.dumps(in_this_process(sys.argv[1])))
    else:
        main()
