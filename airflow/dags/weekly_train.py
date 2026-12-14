"""Keep the model up to date, and predict every day that the pipeline has finished.

Every seventh simulated day the model is retrained, using only failures that were known by then. The
new version becomes champion only if it is better. Then each finished day gets its predictions, in
order, from the model that was champion at that time.

Runs next to the replay. If it falls behind, it catches up by itself, a week at a time.
"""

import datetime as dt

from airflow.sdk import dag, get_current_context, task
from assetiq import DEFAULT_ARGS, logbook, login, settings


@dag(
    description="Weekly retraining, and predictions for every finished day",
    schedule=dt.timedelta(minutes=5),
    start_date=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["assetiq"],
)
def weekly_train():
    @task.short_circuit
    def pick_days() -> dict | None:
        from pipelines.clock import next_model_step

        config = settings()
        todo = next_model_step(logbook().entries(), config.start, config.days)
        print(todo)
        if todo is None:
            return None
        return {"train": str(todo.train or ""), "score": [str(day) for day in todo.score]}

    @task
    def train(todo: dict) -> None:
        from pipelines.clock import Event
        from pipelines.job_runs import run_job

        if not todo["train"]:
            print("not a training day")
            return
        name = f"{settings().prefix}train"
        outcome = run_job(login("pipeline"), name, {"date": todo["train"]})
        day = dt.date.fromisoformat(todo["train"])
        logbook().write(day, Event.TRAINED, get_current_context()["run_id"], outcome.run_id)

    @task
    def score(todo: dict) -> None:
        from pipelines.clock import Event
        from pipelines.job_runs import run_job

        name = f"{settings().prefix}score"
        outcome = run_job(login("pipeline"), name, {"date": ",".join(todo["score"])})
        book, run_id = logbook(), get_current_context()["run_id"]
        for date in todo["score"]:
            book.write(dt.date.fromisoformat(date), Event.SCORED, run_id, outcome.run_id)

    todo = pick_days()
    train(todo) >> score(todo)


weekly_train()
