"""One simulated day, from landing files to checked silver tables."""

from pyspark.sql import SparkSession

from pipelines.bronze import load_bronze
from pipelines.layout import Layout
from pipelines.silver_assets import update_assets, update_maintenance
from pipelines.silver_readings import update_readings
from quality.gate import check_gate
from quality.limits import Limits


def update_silver(spark: SparkSession, layout: Layout, *dates: str) -> None:
    """Update every silver table with what landed on these dates. One date, or a whole backfill."""
    update_readings(spark, layout, *dates)
    update_assets(spark, layout, *dates)
    update_maintenance(spark, layout, *dates)


def run_day(spark: SparkSession, layout: Layout, start: str, date: str, limits: Limits) -> None:
    """Load what landed, update silver, then check it. Raises GateClosed if it can't be trusted."""
    load_bronze(spark, layout, start)
    update_silver(spark, layout, date)
    check_gate(spark, layout, date, limits)
