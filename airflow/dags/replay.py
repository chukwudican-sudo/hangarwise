"""Move the simulated clock: deliver the next day's files.

Every run looks in the logbook first. It does nothing while the pipeline is stopped by the quality
gate, or when the simulated period is over.
"""

import datetime as dt
import os

from airflow.sdk import dag, get_current_context, task
from assetiq import DEFAULT_ARGS, LANDING, logbook, login, next_step, settings


@dag(
    description="Delivers one simulated day of files per run",
    schedule=dt.timedelta(minutes=int(os.environ.get("ASSETIQ_REPLAY_MINUTES", "5"))),
    start_date=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["assetiq"],
)
def replay():
    @task.short_circuit
    def pick_day() -> str | None:
        from pipelines.clock import Step

        todo = next_step()
        print(f"next: {todo.step} {todo.date or ''}")
        # A day that was delivered but never finished is announced again. That restarts the pipeline
        # after an interruption, and delivering twice does no harm.
        return str(todo.date) if todo.step in (Step.DELIVER, Step.PROCESS) else None

    @task(outlets=[LANDING])
    def deliver(date: str) -> None:
        from pipelines.clock import Event
        from simulator.deliver import deliver_day

        config, day = settings(), dt.date.fromisoformat(date)
        sent, skipped = deliver_day(
            login("simulator"), config.folder, config.landing, config.start, day
        )
        print(f"{date}: {sent} files sent, {skipped} were already there")
        # Ask the logbook, not the number of files sent. After a crash between the upload and this
        # line, every file is already there, but the day still has to be written down.
        book = logbook()
        if not any(entry.date == day for entry in book.entries()):
            run_id = get_current_context()["run_id"]
            book.write(day, Event.DELIVERED, run_id, details=f"{sent + skipped} files")

    deliver(pick_day())


replay()
