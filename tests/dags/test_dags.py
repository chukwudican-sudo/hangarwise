"""Every DAG must load, have no cycles, and retry its tasks.

These tests need Airflow, so they run inside the project's Airflow containers:
  docker compose --env-file .env -f airflow/docker-compose.yml exec airflow-scheduler \
    python -m pytest -p no:cacheprovider /opt/airflow/tests
"""

import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("airflow.sdk", reason="runs inside the Airflow image")

from airflow.dag_processing.dagbag import DagBag  # noqa: E402

DAGS_FOLDER = os.environ.get("DAGS_FOLDER", "/opt/airflow/dags")
# The DAGs share a helper file, which Airflow finds by itself but a test has to be pointed to.
sys.path.insert(0, DAGS_FOLDER)


@pytest.fixture(scope="module")
def dagbag():
    # Loading a DAG file also checks it for cycles.
    return DagBag(dag_folder=DAGS_FOLDER)


def test_every_dag_loads(dagbag):
    assert dagbag.import_errors == {}
    expected = {
        "platform_check",
        "replay",
        "daily_pipeline",
        "resend_correction",
        "backfill",
        "weekly_train",
        "daily_plan",
    }
    assert set(dagbag.dags) == expected


def test_every_task_has_retries_with_backoff(dagbag):
    for dag in dagbag.dags.values():
        for task in dag.tasks:
            assert task.retries >= 1, f"{dag.dag_id}.{task.task_id} has no retries"
            assert task.retry_exponential_backoff, f"{dag.dag_id}.{task.task_id} has no backoff"


def test_every_task_uses_the_limited_pool(dagbag):
    """The pool is what keeps us under Free Edition's limit of 5 tasks at once."""
    for dag in dagbag.dags.values():
        for task in dag.tasks:
            assert task.pool == "databricks", f"{dag.dag_id}.{task.task_id}"


def test_no_dag_runs_two_days_at_once(dagbag):
    for dag in dagbag.dags.values():
        assert dag.max_active_runs == 1, dag.dag_id
        assert not dag.catchup, dag.dag_id


def test_pipeline_starts_when_files_land_not_on_a_timer(dagbag):
    signals = {
        asset.uri
        for task in dagbag.dags["replay"].tasks
        for asset in task.outlets
        if task.task_id == "deliver"
    }
    assert signals == {"assetiq://landing/files"}
    waits_for = dagbag.dags["daily_pipeline"].timetable.asset_condition.objects
    assert {asset.uri for asset in waits_for} == signals


def test_a_day_is_either_recorded_or_raises_an_alert(dagbag):
    dag = dagbag.dags["daily_pipeline"]
    assert dag.get_task("gate").downstream_task_ids == {"record_processed", "alert"}
    assert dag.get_task("run_job").upstream_task_ids == {"pick_day"}


def test_airflow_has_no_owner_token_and_no_answers():
    """Airflow only gets the limited logins, and the truth folder isn't connected to it."""
    assert "DATABRICKS_TOKEN" not in os.environ
    assert not list(Path("/opt/assetiq").rglob("eval_truth"))


def test_predictions_wait_for_training(dagbag):
    dag = dagbag.dags["weekly_train"]
    assert dag.get_task("score").upstream_task_ids >= {"train"}
