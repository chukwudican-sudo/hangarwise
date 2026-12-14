"""Process a range of days again, with the same job. Started by hand.

Useful after a change in the code. Every step can be repeated safely, and frozen decisions are never
rewritten. Only days that have already been processed are allowed, so a backfill can't run ahead of
the simulated clock.
"""

import datetime as dt

from airflow.sdk import Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from assetiq import DEFAULT_ARGS, logbook, login, settings


@dag(
    description="Runs the daily job again for a range of days",
    schedule=None,
    start_date=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    params={
        "first_day": Param("2026-01-01", type="string", format="date"),
        "last_day": Param("2026-01-01", type="string", format="date"),
    },
    tags=["assetiq"],
)
def backfill():
    @task
    def run_job() -> None:
        from pipelines.clock import Event
        from pipelines.job_runs import run_pipeline_job

        params, config = get_current_context()["params"], settings()
        first = dt.date.fromisoformat(params["first_day"])
        last = dt.date.fromisoformat(params["last_day"])
        wanted = [first + dt.timedelta(days=n) for n in range((last - first).days + 1)]
        done = {entry.date for entry in logbook().entries() if entry.event is Event.PROCESSED}
        if not wanted or not set(wanted) <= done:
            raise AirflowFailException("Choose days that have already been processed")
        outcome = run_pipeline_job(
            login("pipeline"), f"{config.prefix}daily", config.run, [str(day) for day in wanted]
        )
        if not outcome.gate_open:
            raise AirflowFailException(f"The quality gate is closed.\n{outcome.details}")

    run_job()


backfill()
