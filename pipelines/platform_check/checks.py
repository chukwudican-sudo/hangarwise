"""The seven platform checks. Each one returns its evidence, or raises if the platform falls short.

They are numbered as in the spec, and run in the order 6, 2, 3, 4, 5, 1, 7, because the later
checks use what the earlier ones proved.
"""

import hashlib
import io
import json
import random
import time
from pathlib import Path

import pandas as pd
import requests
from databricks.sdk.errors import NotFound, PermissionDenied
from databricks.sdk.service.catalog import PermissionsChange, Privilege
from databricks.sdk.service.compute import Environment
from databricks.sdk.service.iam import AccessControlRequest, PermissionLevel
from databricks.sdk.service.jobs import JobEnvironment, SparkPythonTask, SubmitTask
from databricks.sdk.service.workspace import ImportFormat

from pipelines.platform_check.helpers import (
    SCHEMA,
    TRUTH_SCHEMA,
    VOLUME,
    CheckFailed,
    Context,
    databricks_cli,
    find_job,
    job_result,
    run_job,
    wait_for_run,
)
from pipelines.workspace import SqlError, identity_client, run_sql, scrub

JOBS_FOLDER = Path(__file__).parent / "jobs"
ROWS_PER_FILE = 10


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def prepare(ctx: Context) -> None:
    """Create the catalog and the temporary test schemas. Safe to run again."""
    for statement in (
        # Free Edition can only create a catalog with SQL. The API asks for a storage address.
        "CREATE CATALOG IF NOT EXISTS assetiq"
        " COMMENT 'Hangarwise. NASA C-MAPSS simulated engine data.'",
        f"CREATE SCHEMA IF NOT EXISTS {SCHEMA} COMMENT 'Temporary: platform check'",
        f"CREATE SCHEMA IF NOT EXISTS {TRUTH_SCHEMA} COMMENT 'Temporary: platform check'",
        f"CREATE VOLUME IF NOT EXISTS {SCHEMA}.files",
    ):
        run_sql(ctx.owner, ctx.warehouse_id, statement)


# --- Check 6: deploy with an Asset Bundle -----------------------------------------------------


def check_bundle(ctx: Context) -> dict:
    for target in ("dev", "prod"):
        databricks_cli("bundle", "validate", "--strict", "-t", target, env=ctx.env)

    def deploy(release: str) -> tuple[int, str]:
        databricks_cli("bundle", "deploy", "-t", "dev", "--var", f"release={release}", env=ctx.env)
        job_id = find_job(ctx.owner, "dev_platform_check_hello")
        return job_id, ctx.owner.jobs.get(job_id).settings.tags["release"]

    first_id, first_tag = deploy("first")
    second_id, second_tag = deploy("second")
    require((first_tag, second_tag) == ("first", "second"), "A second deploy didn't change the job")
    require(first_id == second_id, "A second deploy made a new job instead of updating it")

    return {
        "targets_validated": ["dev", "prod"],
        "update_kept_the_same_job": True,
        "hello_job": run_job(ctx.owner, "dev_platform_check_hello"),
    }


# --- Check 2: upload files to a volume --------------------------------------------------------


def check_volume(ctx: Context) -> dict:
    rng = random.Random(42)
    sizes = {"small.bin": 1_000, "medium.bin": 1_000_000, "large.bin": 10_000_000}
    folder = f"{VOLUME}/{ctx.tag}/upload"
    for name, size in sizes.items():
        content = rng.randbytes(size)
        ctx.owner.files.upload(f"{folder}/{name}", io.BytesIO(content), overwrite=True)
        returned = ctx.owner.files.download(f"{folder}/{name}").contents.read()
        require(
            hashlib.sha256(returned).digest() == hashlib.sha256(content).digest(),
            f"{name} came back different from what was uploaded",
        )
    return {"files": len(sizes), "largest_bytes": max(sizes.values()), "checksums_match": True}


# --- Check 3: Auto Loader ---------------------------------------------------------------------


def check_auto_loader(ctx: Context) -> dict:
    landing = f"{VOLUME}/{ctx.tag}/landing"
    table = f"{SCHEMA}.readings_{ctx.tag}"
    params = (
        "--landing", landing,
        "--checkpoint", f"{VOLUME}/{ctx.tag}/checkpoint",
        "--table", table,
    )  # fmt: skip

    def upload(first: int, last: int, extra_column: bool = False) -> None:
        for number in range(first, last + 1):
            rows = [
                {
                    "engine_id": f"E{number:03d}",
                    "cycle": cycle,
                    "temperature": 500.0 + number + cycle / 10,
                    "event_time": f"2026-01-01T00:{cycle:02d}:00Z",
                }
                | ({"surprise": 1} if extra_column else {})
                for cycle in range(1, ROWS_PER_FILE + 1)
            ]
            body = "\n".join(json.dumps(row) for row in rows).encode()
            ctx.owner.files.upload(
                f"{landing}/batch_{number:03d}.json", io.BytesIO(body), overwrite=True
            )

    def count() -> tuple[int, int]:
        """All rows, and rows counted once per engine and cycle. Equal means no duplicates."""
        row = run_sql(
            ctx.owner,
            ctx.warehouse_id,
            f"SELECT count(*), count(DISTINCT engine_id, cycle) FROM {table}",
        )[0]
        return int(row[0]), int(row[1])

    job = "dev_platform_check_autoload"
    evidence = {}

    upload(1, 2)
    run_job(ctx.owner, job, *params)
    evidence["rows_after_2_files"] = count()[0]
    require(count() == (20, 20), f"Expected 20 rows from 2 files, got {count()}")

    run_job(ctx.owner, job, *params)
    evidence["rows_after_rerun"] = count()[0]
    require(count() == (20, 20), "Running again without new files changed the table")

    # Now cancel a run while it is halfway through 30 new files, then let a new run finish the work.
    upload(3, 32)
    started = ctx.owner.jobs.run_now(find_job(ctx.owner, job), python_params=list(params))
    while count()[0] == 20:
        state = ctx.owner.jobs.get_run(started.run_id).state.life_cycle_state.value
        require(state not in ("TERMINATED", "INTERNAL_ERROR"), "The run ended without new rows")
        time.sleep(1)
    ctx.owner.jobs.cancel_run(started.run_id)
    wait_for_run(ctx.owner, started.run_id)
    halfway = count()[0]
    evidence["rows_when_cancelled"] = halfway
    require(20 < halfway < 320, f"Inconclusive: cancelled at {halfway} rows, not halfway")

    run_job(ctx.owner, job, *params)
    evidence["rows_after_resume"] = count()[0]
    require(count() == (320, 320), f"Expected 320 rows after resuming, got {count()}")

    # A column nobody expected must be kept on the side, not break the job or vanish.
    upload(33, 33, extra_column=True)
    run_job(ctx.owner, job, *params)
    rescued = run_sql(
        ctx.owner,
        ctx.warehouse_id,
        f"SELECT count(*) FROM {table} WHERE _rescued_data LIKE '%surprise%'",
    )[0][0]
    evidence["rows_with_rescued_column"] = int(rescued)
    require(int(rescued) == ROWS_PER_FILE, "The unexpected column was not rescued")
    return evidence


# --- Check 4: MLflow registry -----------------------------------------------------------------


def check_models(ctx: Context) -> dict:
    result = run_job(ctx.owner, "dev_platform_check_models", "--model", f"{SCHEMA}.model_{ctx.tag}")
    require(result["champion_predicts_before"] == 20.0, "The champion was not version 1")
    require(result["champion_predicts_after"] == 30.0, "Swapping the champion had no effect")
    return result


# --- Check 5: separate logins -----------------------------------------------------------------


def check_identities(ctx: Context) -> dict:
    truth, allowed = f"{TRUTH_SCHEMA}.secret_{ctx.tag}", f"{SCHEMA}.open_{ctx.tag}"
    for table in (truth, allowed):
        run_sql(
            ctx.owner,
            ctx.warehouse_id,
            f"CREATE OR REPLACE TABLE {table} AS SELECT id FROM range(5)",
        )

    clients = {name: identity_client(ctx.env, name) for name in ("pipeline", "backtest")}
    for name, client in clients.items():
        login = client.config.client_id
        read = [Privilege.USE_SCHEMA, Privilege.SELECT]
        grants = [("catalog", "assetiq", [Privilege.USE_CATALOG]), ("schema", SCHEMA, read)]
        if name == "backtest":
            grants.append(("schema", TRUTH_SCHEMA, read))
        for kind, full_name, privileges in grants:
            ctx.owner.grants.update(
                kind, full_name, changes=[PermissionsChange(add=privileges, principal=login)]
            )
        ctx.owner.permissions.update(
            "warehouses",
            ctx.warehouse_id,
            access_control_list=[
                AccessControlRequest(
                    service_principal_name=login, permission_level=PermissionLevel.CAN_USE
                )
            ],
        )

    def direct_read(name: str, table: str) -> str:
        try:
            rows = run_sql(clients[name], ctx.warehouse_id, f"SELECT count(*) FROM {table}")
            return f"read {rows[0][0]} rows"
        except (SqlError, PermissionDenied) as error:
            return f"refused: {scrub(str(error)).splitlines()[0][:160]}"

    def job_read(name: str, table: str) -> dict:
        """The same read, inside a Spark job that the limited login starts itself."""
        client = clients[name]
        home = f"/Workspace/Users/{client.config.client_id}/read_table.py"
        client.workspace.upload(
            home, (JOBS_FOLDER / "read_table.py").read_bytes(), format=ImportFormat.AUTO,
            overwrite=True,
        )  # fmt: skip
        started = client.jobs.submit(
            run_name=f"platform_check_read_as_{name}",
            tasks=[
                SubmitTask(
                    task_key="read",
                    environment_key="standard",
                    spark_python_task=SparkPythonTask(
                        python_file=home, parameters=["--table", table]
                    ),
                )
            ],
            environments=[
                JobEnvironment(
                    environment_key="standard", spec=Environment(environment_version="5")
                )
            ],
        )
        result = job_result(client, wait_for_run(client, started.run_id))
        require(result["user"] == client.config.client_id, "The job ran under the wrong login")
        return {"allowed": result["allowed"], "run_id": result["run_id"]}

    evidence = {
        "pipeline_reads_open_table": direct_read("pipeline", allowed),
        "pipeline_reads_truth": direct_read("pipeline", truth),
        "backtest_reads_truth": direct_read("backtest", truth),
        "pipeline_job_reads_open_table": job_read("pipeline", allowed),
        "pipeline_job_reads_truth": job_read("pipeline", truth),
        "backtest_job_reads_truth": job_read("backtest", truth),
    }

    # The lock is worthless if the pipeline login could simply give itself the key.
    try:
        clients["pipeline"].grants.update(
            "schema",
            TRUTH_SCHEMA,
            changes=[
                PermissionsChange(
                    add=[Privilege.SELECT], principal=clients["pipeline"].config.client_id
                )
            ],
        )
        evidence["pipeline_grants_itself_access"] = "allowed"
    except (PermissionDenied, NotFound) as error:
        evidence["pipeline_grants_itself_access"] = f"refused: {scrub(str(error))[:160]}"

    require(evidence["pipeline_reads_open_table"] == "read 5 rows", "Pipeline can't read its data")
    require(evidence["backtest_reads_truth"] == "read 5 rows", "Backtest can't read the truth")
    require(
        evidence["pipeline_reads_truth"].startswith("refused"), "Pipeline CAN read the truth table"
    )
    require(evidence["pipeline_job_reads_open_table"]["allowed"], "Pipeline job can't read")
    require(evidence["backtest_job_reads_truth"]["allowed"], "Backtest job can't read the truth")
    require(not evidence["pipeline_job_reads_truth"]["allowed"], "Pipeline job CAN read the truth")
    require(
        evidence["pipeline_grants_itself_access"].startswith("refused"),
        "The pipeline login can give itself access to the truth",
    )
    return evidence


# --- Check 1: Airflow runs a Databricks job ---------------------------------------------------


def check_airflow(ctx: Context) -> dict:
    base = "http://localhost:8090"
    try:
        token = requests.post(
            f"{base}/auth/token",
            json={"username": "admin", "password": ctx.env["AIRFLOW_ADMIN_PASSWORD"]},
            timeout=30,
        ).json()["access_token"]
    except requests.ConnectionError as error:
        raise CheckFailed("Airflow isn't running. Start it first, see README.md") from error
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"
    dag = f"{base}/api/v2/dags/platform_check"
    session.patch(dag, json={"is_paused": False}, timeout=30).raise_for_status()

    def trigger(job_name: str) -> dict:
        response = session.post(
            f"{dag}/dagRuns",
            json={"logical_date": None, "conf": {"job_name": job_name}},
            timeout=30,
        )
        response.raise_for_status()
        run_id = response.json()["dag_run_id"]
        deadline = time.monotonic() + 1500
        while time.monotonic() < deadline:
            state = session.get(f"{dag}/dagRuns/{run_id}", timeout=30).json()["state"]
            if state in ("success", "failed"):
                task = session.get(
                    f"{dag}/dagRuns/{run_id}/taskInstances/run_databricks_job", timeout=30
                ).json()
                return {"dag_run": run_id, "state": state, "tries": task["try_number"]}
            time.sleep(5)
        raise CheckFailed(f"Airflow run {run_id} never finished")

    evidence = {
        "working_job": trigger("dev_platform_check_hello"),
        "broken_job": trigger("dev_platform_check_broken"),
    }
    require(evidence["working_job"]["state"] == "success", "Airflow failed a job that works")
    require(evidence["broken_job"]["state"] == "failed", "Airflow missed a job that failed")
    return evidence


# --- Check 7: BI connection, without Power BI itself ------------------------------------------


def check_bi(ctx: Context) -> dict:
    table, target = f"{SCHEMA}.bi_{ctx.tag}", f"{VOLUME}/{ctx.tag}/bi_export"
    run_sql(
        ctx.owner,
        ctx.warehouse_id,
        f"CREATE OR REPLACE TABLE {table} AS "
        "SELECT concat('E', id) AS engine_id, CAST(id * 1.5 AS DOUBLE) AS cost FROM range(100)",
    )
    query = f"SELECT engine_id, cost FROM {table} ORDER BY engine_id"
    warehouse = [(row[0], float(row[1])) for row in run_sql(ctx.owner, ctx.warehouse_id, query)]

    run_job(ctx.owner, "dev_platform_check_export", "--table", table, "--target", target)
    parts = [
        pd.read_parquet(io.BytesIO(ctx.owner.files.download(item.path).contents.read()))
        for item in ctx.owner.files.list_directory_contents(target)
        if item.path.endswith(".parquet")
    ]
    exported = sorted(pd.concat(parts).itertuples(index=False, name=None))
    require(len(warehouse) == 100, "The warehouse returned the wrong number of rows")
    require(exported == warehouse, "The Parquet export differs from the table")
    return {
        "warehouse_rows": len(warehouse),
        "parquet_matches_warehouse": True,
        "power_bi_desktop": "not tested yet (phase 8)",
    }


# --- Extra: libraries needed later ------------------------------------------------------------


def check_packages(ctx: Context) -> dict:
    result = run_job(ctx.owner, "dev_platform_check_packages")
    require(result["optimizer_solved"], "OR-Tools installed but didn't solve a tiny problem")
    return result
