"""Every DAG must load, have no cycles, and retry its tasks.

These tests need Airflow, so they run inside the project's Airflow containers:
  docker compose --env-file .env -f airflow/docker-compose.yml exec airflow-scheduler \
    python -m pytest -p no:cacheprovider /opt/airflow/tests
"""

import os

import pytest

pytest.importorskip("airflow.sdk", reason="runs inside the Airflow image")

from airflow.dag_processing.dagbag import DagBag  # noqa: E402

DAGS_FOLDER = os.environ.get("DAGS_FOLDER", "/opt/airflow/dags")


@pytest.fixture(scope="module")
def dagbag():
    # Loading a DAG file also checks it for cycles.
    return DagBag(dag_folder=DAGS_FOLDER)


def test_every_dag_loads(dagbag):
    assert dagbag.import_errors == {}
    assert "platform_check" in dagbag.dags


def test_every_task_has_retries_with_backoff(dagbag):
    for dag in dagbag.dags.values():
        for task in dag.tasks:
            assert task.retries >= 1, f"{dag.dag_id}.{task.task_id} has no retries"
            assert task.retry_exponential_backoff, f"{dag.dag_id}.{task.task_id} has no backoff"


def test_databricks_tasks_share_the_limited_pool(dagbag):
    """The pool is what keeps us under Free Edition's limit of 5 tasks at once."""
    for dag in dagbag.dags.values():
        for task in dag.tasks:
            if "Databricks" in type(task).__name__:
                assert task.pool == "databricks", f"{dag.dag_id}.{task.task_id}"
