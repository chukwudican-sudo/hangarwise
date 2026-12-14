"""Start the daily job on Databricks, wait for it, and say how it ended."""

import time
from dataclasses import dataclass

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.jobs import Run, RunLifeCycleState, RunResultState

OVER = {RunLifeCycleState.TERMINATED, RunLifeCycleState.SKIPPED, RunLifeCycleState.INTERNAL_ERROR}


class JobFailed(Exception):
    """The job broke. That is different from a closed gate, which is a normal answer."""


@dataclass(frozen=True)
class Outcome:
    run_id: int
    gate_open: bool
    details: str


def _parameters(run: Run) -> dict[str, str]:
    return {p.name: p.value or p.default for p in run.job_parameters or []}


def run_job(
    client: WorkspaceClient, job_name: str, wanted: dict[str, str], poll_s: int = 10
) -> Outcome:
    """Start a job with these parameters and wait for it."""
    jobs = list(client.jobs.list(name=job_name))
    if len(jobs) != 1:
        raise JobFailed(f"Expected one job named {job_name}, found {len(jobs)}")
    job_id = jobs[0].job_id

    # If Airflow was interrupted, its job may still be running. Join that run instead of starting a
    # second one for the same day.
    run_id = None
    for active in client.jobs.list_runs(job_id=job_id, active_only=True):
        if wanted.items() <= _parameters(client.jobs.get_run(active.run_id)).items():
            run_id = active.run_id
    if run_id is None:
        run_id = client.jobs.run_now(job_id, job_parameters=wanted).run_id

    while (run := client.jobs.get_run(run_id)).state.life_cycle_state not in OVER:
        time.sleep(poll_s)
    if run.state.result_state is RunResultState.SUCCESS:
        return Outcome(run_id, True, "")
    error = client.jobs.get_run_output(run.tasks[-1].run_id).error or run.state.state_message or ""
    if "GateClosed" in error:
        return Outcome(run_id, False, error[error.index("GateClosed") :][:1500])
    raise JobFailed(f"Databricks run {run_id}: {error[:1500]}")


def run_pipeline_job(
    client: WorkspaceClient, job_name: str, simulated_run: str, dates: list[str], poll_s: int = 10
) -> Outcome:
    """The daily job, for one or more simulated days."""
    return run_job(client, job_name, {"run": simulated_run, "date": ",".join(dates)}, poll_s)
