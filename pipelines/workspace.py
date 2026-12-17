"""Talk to the Databricks workspace from this computer: settings, logins and SQL."""

import re
import time
from pathlib import Path

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import ExecuteStatementRequestOnWaitTimeout, StatementState

REPO = Path(__file__).resolve().parents[1]
ENV_FILE = REPO / ".env"
CATALOG = "assetiq"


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
    return execute(client, warehouse_id, statement)[1]


def execute(client: WorkspaceClient, warehouse_id: str, statement: str) -> tuple[str, list]:
    """Like run_sql, and also return the statement's id, to look it up in the query history."""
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
    rows, part = [], response.result
    while part:
        rows += part.data_array or []
        # Large results come in parts, and only the first one is in the answer.
        if part.next_chunk_index is None:
            break
        part = client.statement_execution.get_statement_result_chunk_n(
            response.statement_id, part.next_chunk_index
        )
    return response.statement_id, rows
