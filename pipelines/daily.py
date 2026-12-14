"""One simulated day, from landing files to gold."""

from dataclasses import dataclass

from pyspark.sql import SparkSession

from pipelines.bronze import load_bronze
from pipelines.gold import Reference, update_gold
from pipelines.layout import Layout
from pipelines.silver_assets import update_assets, update_maintenance
from pipelines.silver_readings import update_readings
from pipelines.snapshots import take_snapshot
from quality.gate import check_gate
from quality.limits import Limits


@dataclass(frozen=True)
class Period:
    """The simulated period: its first day, as yyyy-MM-dd, and its length."""

    start: str
    days: int


def update_silver(spark: SparkSession, layout: Layout, *dates: str) -> None:
    """Update every silver table with what landed on these dates. One date, or a whole backfill."""
    update_readings(spark, layout, *dates)
    update_assets(spark, layout, *dates)
    update_maintenance(spark, layout, *dates)


def run_days(
    spark: SparkSession,
    layout: Layout,
    period: Period,
    limits: Limits,
    reference: Reference,
    *dates: str,
) -> None:
    """Process one or more days. Raises GateClosed, and leaves gold alone, if data can't be trusted.

    Every date is checked before gold is touched. Snapshots that already exist are never rewritten.
    """
    load_bronze(spark, layout, period.start)
    update_silver(spark, layout, *dates)
    for date in dates:
        check_gate(spark, layout, date, limits)
    update_gold(spark, layout, reference, period.start, period.days, *dates)
    for date in dates:
        take_snapshot(spark, layout, reference, limits, date)
