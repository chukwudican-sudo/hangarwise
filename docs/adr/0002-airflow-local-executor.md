# 2. Run Airflow in Docker with LocalExecutor

Date: 2026-12-13. Status: accepted.

## Context
Airflow schedules the pipeline, but all the heavy work happens on Databricks. An Airflow task here only starts a job and waits for it. The official Docker setup adds Redis and a separate Celery worker, which are meant for spreading heavy tasks over many machines.

## Decision
Use Airflow 3.4.1 with LocalExecutor, which runs tasks inside the scheduler. Put every Databricks task in one shared pool of 5 slots.

## Consequences
- The whole setup uses about 1 GB of memory.
- The pool keeps us under Free Edition's limit of 5 tasks at once, even when several DAGs run together. A test fails if a Databricks task isn't in the pool or has no retries.
- The page is only reachable from the same computer, on port 8090.
- It can't grow beyond one machine. If that were ever needed, the executor is one setting.

## Alternatives
- **CeleryExecutor:** more moving parts and memory, with no benefit for tasks that only wait.
- **Databricks' own scheduler:** simpler, but it ties the orchestration to Databricks, and the local fallback would have no scheduler.
