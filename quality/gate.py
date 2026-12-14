"""The gate: nothing after silver runs while a stop-level problem is open."""

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from pipelines.layout import Layout
from quality.checks import run_checks
from quality.limits import Limits


class GateClosed(Exception):
    """The data can't be trusted. Everything downstream has to wait for a corrected file."""


def open_problems(
    spark: SparkSession, layout: Layout, date: str
) -> list[tuple[str, str, str, str]]:
    """Failed stop-level checks on this date or earlier: date, check, base and details."""
    rows = (
        spark.table(layout.table("silver", "dq_results"))
        .where("severity = 'stop' AND NOT passed")
        .where(F.col("arrival_date") <= F.lit(date).cast("date"))
        .orderBy("arrival_date", "check_name", "scope")
        .collect()
    )
    return [(str(r["arrival_date"]), r["check_name"], r["scope"], r["details"]) for r in rows]


def check_gate(spark: SparkSession, layout: Layout, date: str, limits: Limits) -> None:
    """Check today, check every still-open problem again, and raise if any is left.

    The second look is what opens the gate: once a corrected file has landed, the same check on the
    same day passes, and the pipeline continues without anyone having to reset it.
    """
    still_open = (
        {day for day, *_ in open_problems(spark, layout, date)}
        if _has_results(spark, layout)
        else set()
    )
    for day in sorted(still_open | {date}):
        run_checks(spark, layout, day, limits)
    problems = open_problems(spark, layout, date)
    if problems:
        lines = [f"{day} {check} at {base}: {details}" for day, check, base, details in problems]
        raise GateClosed("The pipeline is stopped until this is fixed:\n" + "\n".join(lines))


def _has_results(spark: SparkSession, layout: Layout) -> bool:
    return spark.catalog.tableExists(layout.table("silver", "dq_results"))
