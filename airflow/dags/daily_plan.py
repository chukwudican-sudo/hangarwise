"""Plan the maintenance for every evening that has its predictions.

Next to the predictions, a plan is made for every what-if scenario of the dashboard. If this falls
behind the replay, it catches up by itself, a few days at a time and always in order.
"""

import datetime as dt

from airflow.sdk import dag, get_current_context, task
from assetiq import DEFAULT_ARGS, logbook, login, settings


@dag(
    description="A checked maintenance plan for every evening, in every what-if scenario",
    schedule=dt.timedelta(minutes=5),
    start_date=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["assetiq"],
)
def daily_plan():
    @task.short_circuit
    def pick_days() -> list[str]:
        from pipelines.clock import next_plan_days

        config = settings()
        todo = [str(day) for day in next_plan_days(logbook().entries(), config.start, config.days)]
        print(todo or "nothing to plan yet")
        return todo

    @task
    def plan(todo: list[str]) -> None:
        from pipelines.clock import Event
        from pipelines.job_runs import run_job

        name = f"{settings().prefix}plan"
        outcome = run_job(login("pipeline"), name, {"date": ",".join(todo)})
        book, run_id = logbook(), get_current_context()["run_id"]
        for date in todo:
            book.write(dt.date.fromisoformat(date), Event.PLANNED, run_id, outcome.run_id)

    plan(pick_days())


daily_plan()
