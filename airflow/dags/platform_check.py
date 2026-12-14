"""Platform check 1: can Airflow start a Databricks job and see how it ended?

Trigger it by hand. The job_name parameter picks the job, so the same DAG is run once with a job
that works and once with a job that is broken on purpose. The second run must show up as failed.
"""

from datetime import timedelta

from airflow.providers.databricks.operators.databricks import DatabricksRunNowOperator
from airflow.sdk import DAG, Param

with DAG(
    dag_id="platform_check",
    description="Starts a Databricks job and reports whether it worked",
    schedule=None,
    catchup=False,
    max_active_runs=1,
    default_args={
        "retries": 1,
        "retry_delay": timedelta(seconds=30),
        "retry_exponential_backoff": True,
        "execution_timeout": timedelta(minutes=20),
    },
    params={
        "job_name": Param(
            "dev_platform_check_hello",
            type="string",
            description="Name of the Databricks job to run",
        )
    },
    tags=["platform"],
):
    DatabricksRunNowOperator(
        task_id="run_databricks_job",
        job_name="{{ params.job_name }}",
        pool="databricks",
        polling_period_seconds=10,
    )
