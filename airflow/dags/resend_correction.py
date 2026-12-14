"""Ask the supplier for a corrected file, for the day on which the gate closed. Started by hand.

After it lands, the daily pipeline starts by itself, checks that day again, and opens the gate.
"""

import datetime as dt

from airflow.sdk import dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException
from assetiq import DEFAULT_ARGS, LANDING, logbook, login, next_step, settings


@dag(
    description="Delivers the corrected file for the day that stopped the pipeline",
    schedule=None,
    start_date=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["assetiq"],
)
def resend_correction():
    @task(outlets=[LANDING])
    def deliver_correction() -> None:
        from pipelines.clock import Event, Step
        from simulator.deliver import deliver_corrections

        todo, config = next_step(), settings()
        if todo.step is not Step.WAIT:
            raise AirflowFailException("The gate isn't closed, so there is nothing to correct")
        files = deliver_corrections(login("simulator"), config.folder, config.landing, todo.date)
        if not files:
            raise AirflowFailException(f"The supplier has no corrected file for {todo.date}")
        logbook().write(
            todo.date, Event.CORRECTED, get_current_context()["run_id"], details=f"{files} files"
        )

    deliver_correction()


resend_correction()
