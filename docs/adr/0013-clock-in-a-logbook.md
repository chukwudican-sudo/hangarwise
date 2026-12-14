# 13. Keep the simulated clock in a logbook table

Date: 2026-12-14. Status: accepted.

## Context
Ninety simulated days take several hours on the free platform, and its daily quota can cut a run off at any point. The laptop that runs Airflow can also go to sleep or crash. The replay has to continue at exactly the right day, without skipping one and without doing one twice.

## Decision
Write down everything that happens in one append-only table, `pipeline_runs`. What to do next is a pure function of that table: look at the first day that isn't processed, and at its newest event. Airflow remembers nothing that matters.

- The replay DAG delivers one day of files. The daily pipeline starts when files have landed, not on a timer.
- One Databricks job handles a whole simulated day, because starting compute takes longer than most of the steps.
- Before starting a job, the pipeline looks for one that is already running for the same day, and joins it.
- A closed quality gate writes `gate_closed` and ends the run in red. The replay waits until a corrected file has been requested and has landed.

## Consequences
- The scheduler was killed in the middle of a job. After the restart it joined the running job and continued with the next day.
- If a job finishes while Airflow is down for a long time, the day may be run a second time. That costs a few minutes and changes nothing, because every step can be repeated.
- The logbook also answers "when was this data last refreshed" for the dashboard.
- One simulated day takes about three minutes, so ninety days take four to five hours.

## Alternatives
- **Airflow's own schedule and backfill:** the natural choice for real dates, but then the state lives in Airflow's database, and losing that loses the position.
- **One Databricks job for all 90 days:** faster, but there would be nothing to orchestrate, and one failure would stop everything.
