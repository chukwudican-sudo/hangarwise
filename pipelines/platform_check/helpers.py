"""Small helpers shared by the checks: settings, SQL, running jobs."""

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.jobs import Run, RunResultState
from databricks.sdk.service.sql import ExecuteStatementRequestOnWaitTimeout, StatementState

REPO = Path(__file__).resolve().parents[2]
ENV_FILE = REPO / ".env"

CATALOG = "assetiq"
SCHEMA = f"{CATALOG}.platform_check"
TRUTH_SCHEMA = f"{CATALOG}.platform_check_truth"
VOLUME = f"/Volumes/{CATALOG}/platform_check/files"


class CheckFailed(Exception):
    """The platform answered, but not in the way the project needs."""


class SqlError(Exception):
    """Databricks refused or failed a SQL statement."""


def read_env() -> dict[str, str]:
    """Read the project's .env file, so the checks can be run without loading it by hand."""
    values = {}
    for line in ENV_FILE.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


@dataclass
class Context:
    """What every check needs. The tag keeps the tables and files of separate runs apart."""

    owner: WorkspaceClient
    warehouse_id: str
    env: dict[str, str]
    tag: str


def owner_client(env: dict[str, str]) -> WorkspaceClient:
    return WorkspaceClient(
        host=env["DATABRICKS_HOST"], token=env["DATABRICKS_TOKEN"], auth_type="pat"
    )


def identity_client(env: dict[str, str], name: str) -> WorkspaceClient:
    """Log in as one of the limited identities, for example "pipeline" or "backtest"."""
    prefix = f"ASSETIQ_{name.upper()}"
    return WorkspaceClient(
        host=env["DATABRICKS_HOST"],
        client_id=env[f"{prefix}_CLIENT_ID"],
        client_secret=env[f"{prefix}_CLIENT_SECRET"],
        # Without this, a DATABRICKS_TOKEN in the shell would compete with the client secret,
        # and the test could end up running as the workspace owner.
        auth_type="oauth-m2m",
    )


def scrub(text: str) -> str:
    """Remove anything that identifies the account, because the report goes on GitHub."""
    # The client library adds the login settings to the end of its error messages.
    text = re.sub(r"\s*Config: host=.*", "", text, flags=re.DOTALL)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<user>", text)
    return re.sub(r"https://[\w.-]*databricks\.com", "<workspace>", text)


def run_sql(client: WorkspaceClient, warehouse_id: str, statement: str) -> list[list[str]]:
    """Run one SQL statement on the warehouse and return its rows as text."""
    response = client.statement_execution.execute_statement(
        statement=statement,
        warehouse_id=warehouse_id,
        wait_timeout="50s",
        on_wait_timeout=ExecuteStatementRequestOnWaitTimeout.CONTINUE,
    )
    while response.status.state in (StatementState.PENDING, StatementState.RUNNING):
        time.sleep(2)
        response = client.statement_execution.get_statement(response.statement_id)
    if response.status.state != StatementState.SUCCEEDED:
        message = response.status.error.message if response.status.error else "no message"
        raise SqlError(scrub(message))
    return (response.result.data_array if response.result else None) or []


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
