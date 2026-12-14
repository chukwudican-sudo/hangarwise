"""Small helpers shared by the checks: settings, SQL, running jobs."""

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.jobs import Run, RunResultState

from pipelines.workspace import CATALOG, REPO, scrub

SCHEMA = f"{CATALOG}.platform_check"
TRUTH_SCHEMA = f"{CATALOG}.platform_check_truth"
VOLUME = f"/Volumes/{CATALOG}/platform_check/files"


class CheckFailed(Exception):
    """The platform answered, but not in the way the project needs."""


@dataclass
class Context:
    """What every check needs. The tag keeps the tables and files of separate runs apart."""

    owner: WorkspaceClient
    warehouse_id: str
    env: dict[str, str]
    tag: str


def databricks_cli(*args: str, env: dict[str, str]) -> str:
    """Run the Databricks CLI inside the bundle folder. Raises if the command fails."""
    cli = shutil.which("databricks")
    if not cli:
        raise CheckFailed("The Databricks CLI is not installed")
    result = subprocess.run(
        [cli, *args],
        cwd=REPO / "bundle",
        env={
            **os.environ,
            "DATABRICKS_HOST": env["DATABRICKS_HOST"],
            "DATABRICKS_TOKEN": env["DATABRICKS_TOKEN"],
            "DATABRICKS_AITOOLS_AUTO_INSTALL": "false",
        },
        capture_output=True,
        text=True,
    )
    output = result.stdout + result.stderr
    if result.returncode != 0:
        raise CheckFailed(scrub(output)[-600:])
    return output


def find_job(client: WorkspaceClient, name: str) -> int:
    jobs = list(client.jobs.list(name=name))
    if len(jobs) != 1:
        raise CheckFailed(f"Expected exactly one job named {name}, found {len(jobs)}")
    return jobs[0].job_id


def job_result(client: WorkspaceClient, run: Run) -> dict:
    """Read the RESULT line that every check job prints."""
    output = client.jobs.get_run_output(run.tasks[0].run_id)
    if run.state.result_state != RunResultState.SUCCESS:
        raise CheckFailed(scrub(f"Job run failed: {output.error or run.state.state_message}"))
    for line in (output.logs or "").splitlines():
        if line.startswith("RESULT "):
            return json.loads(line.removeprefix("RESULT ")) | {"run_id": run.run_id}
    raise CheckFailed("The job succeeded but printed no RESULT line")


def wait_for_run(client: WorkspaceClient, run_id: int, timeout_s: int = 1200) -> Run:
    """Wait until a run is over, whatever the outcome, and return it."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        run = client.jobs.get_run(run_id)
        if run.state.life_cycle_state.value in ("TERMINATED", "SKIPPED", "INTERNAL_ERROR"):
            return run
        time.sleep(5)
    raise CheckFailed(f"Run {run_id} was still going after {timeout_s} seconds")


def run_job(client: WorkspaceClient, name: str, *params: str) -> dict:
    """Start a job by name, wait for it, and return its RESULT."""
    started = client.jobs.run_now(find_job(client, name), python_params=list(params) or None)
    return job_result(client, wait_for_run(client, started.run_id))
