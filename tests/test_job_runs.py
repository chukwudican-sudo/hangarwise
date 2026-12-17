"""Starting the Databricks job: once per day, and telling a closed gate from a crash."""

from types import SimpleNamespace
from unittest.mock import create_autospec

import pytest
from databricks.sdk.service.jobs import RunLifeCycleState, RunResultState
from databricks.sdk.service.sql import StatementExecutionAPI, StatementState

from pipelines.job_runs import JobFailed, run_pipeline_job
from pipelines.workspace import run_sql


class FakeJobs:
    """A Databricks with one job. Each run is still running at the first look, then it is over."""

    def __init__(self, result=RunResultState.SUCCESS, error=None, active=()):
        self.result, self.error = result, error
        self.active = {number: params for number, params in active}
        self.started, self.looks = [], {}

    def list(self, name):
        return [SimpleNamespace(job_id=7)] if name == "dev_daily" else []

    def list_runs(self, job_id, active_only):
        return [SimpleNamespace(run_id=number) for number in self.active]

    def run_now(self, job_id, job_parameters):
        self.started.append(job_parameters)
        return SimpleNamespace(run_id=100)

    def get_run(self, run_id):
        self.looks[run_id] = self.looks.get(run_id, 0) + 1
        over = self.looks[run_id] > 1
        state = RunLifeCycleState.TERMINATED if over else RunLifeCycleState.RUNNING
        params = self.active.get(run_id, {})
        return SimpleNamespace(
            state=SimpleNamespace(
                life_cycle_state=state, result_state=self.result if over else None, state_message=""
            ),
            tasks=[SimpleNamespace(run_id=run_id * 10)],
            job_parameters=[
                SimpleNamespace(name=n, value=v, default=None) for n, v in params.items()
            ],
        )

    def get_run_output(self, run_id):
        return SimpleNamespace(error=self.error)


def run(jobs, dates=("2026-01-05",)):
    client = SimpleNamespace(jobs=jobs)
    return run_pipeline_job(client, "dev_daily", "backtest_seed1", list(dates), poll_s=0)


def test_success_means_the_gate_is_open():
    jobs = FakeJobs()
    outcome = run(jobs)
    assert outcome.gate_open and outcome.run_id == 100
    assert jobs.started == [{"run": "backtest_seed1", "date": "2026-01-05"}]


def test_a_closed_gate_is_an_answer_not_an_error():
    error = "Traceback ... quality.gate.GateClosed: stopped until fixed:\n2026-01-05 unit_drift"
    outcome = run(FakeJobs(RunResultState.FAILED, error))
    assert not outcome.gate_open
    assert outcome.details.startswith("GateClosed") and "unit_drift" in outcome.details


def test_any_other_failure_is_an_error():
    with pytest.raises(JobFailed, match="out of memory"):
        run(FakeJobs(RunResultState.FAILED, "out of memory"))


def test_an_interrupted_airflow_joins_the_run_that_is_still_going():
    mine = {"run": "backtest_seed1", "date": "2026-01-05"}
    jobs = FakeJobs(active=[(55, mine)])
    assert run(jobs).run_id == 55
    assert jobs.started == []


def test_a_run_for_another_day_is_not_mistaken_for_this_one():
    jobs = FakeJobs(active=[(55, {"run": "backtest_seed1", "date": "2026-01-04"})])
    assert run(jobs).run_id == 100
    assert len(jobs.started) == 1


def test_unknown_job_is_reported():
    with pytest.raises(JobFailed, match="found 0"):
        run_pipeline_job(SimpleNamespace(jobs=FakeJobs()), "typo", "r", ["2026-01-05"], poll_s=0)


# --- SQL results ------------------------------------------------------------------------------


def test_large_results_arrive_completely():
    """Databricks sends them in parts. Reading only the first part would lose rows in silence."""
    parts = {
        0: SimpleNamespace(data_array=[["1"], ["2"]], next_chunk_index=1),
        1: SimpleNamespace(data_array=[["3"]], next_chunk_index=2),
        2: SimpleNamespace(data_array=[["4"]], next_chunk_index=None),
    }
    answer = SimpleNamespace(
        statement_id="s", status=SimpleNamespace(state=StatementState.SUCCEEDED), result=parts[0]
    )
    # A fake with the real library's method names, so a misspelled name fails here too.
    statements = create_autospec(StatementExecutionAPI, instance=True)
    statements.execute_statement.return_value = answer
    statements.get_statement_result_chunk_n.side_effect = lambda statement, index: parts[index]
    client = SimpleNamespace(statement_execution=statements)
    assert run_sql(client, "warehouse", "SELECT 1") == [["1"], ["2"], ["3"], ["4"]]
    answer.result = None
    assert run_sql(client, "warehouse", "CREATE TABLE x") == []
