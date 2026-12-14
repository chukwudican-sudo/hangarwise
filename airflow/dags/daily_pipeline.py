"""Run the pipeline for one simulated day, and raise an alert if the quality gate closes.

Starts when new files have landed. The work itself happens in one Databricks job. Starting compute
is the slow part there, so one job per day is much faster than one per step.
"""

import datetime as dt

from airflow.sdk import dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from assetiq import DEFAULT_ARGS, LANDING, logbook, login, next_step, settings


@dag(
    description="Landing files to gold for one simulated day",
    schedule=[LANDING],
    start_date=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["assetiq"],
)
def daily_pipeline():
    @task.short_circuit
    def pick_day() -> str | None:
        from pipelines.clock import Step

        todo = next_step()
        print(f"next: {todo.step} {todo.date or ''}")
        return str(todo.date) if todo.step is Step.PROCESS else None

    @task
    def run_job(date: str) -> dict:
        from pipelines.job_runs import run_pipeline_job

        config = settings()
        outcome = run_pipeline_job(login("pipeline"), f"{config.prefix}daily", config.run, [date])
        print(outcome)
        return {"date": date, **vars(outcome)}

    @task.branch
    def gate(outcome: dict) -> str:
        return "record_processed" if outcome["gate_open"] else "alert"

    @task
    def record_processed(outcome: dict) -> None:
        from pipelines.clock import Event

        logbook().write(
            dt.date.fromisoformat(outcome["date"]),
            Event.PROCESSED,
            get_current_context()["run_id"],
            outcome["run_id"],
        )

    @task
    def alert(outcome: dict) -> None:
        from pipelines.clock import Event

        logbook().write(
            dt.date.fromisoformat(outcome["date"]),
            Event.GATE_CLOSED,
            get_current_context()["run_id"],
            outcome["run_id"],
            outcome["details"],
        )
        # Ends this run in red, so nobody can miss it. The replay waits until a fix has arrived.
        raise AirflowFailException(f"The quality gate is closed.\n{outcome['details']}")

    outcome = run_job(pick_day())
    gate(outcome) >> [record_processed(outcome), alert(outcome)]


daily_pipeline()
