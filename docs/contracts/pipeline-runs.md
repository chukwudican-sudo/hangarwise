# Contract: pipeline runs

The logbook of the pipeline, and its clock. It answers two questions: which simulated day comes next, and when was the data last refreshed?

Owner: pipeline. Schema: `assetiq.gold` (dev: `assetiq.dev_gold`). Written by the Airflow tasks, through `pipelines/clock.py`. **Freshness:** immediately.

Airflow keeps no state of its own that matters. If it is wiped, the replay continues at the right day, because everything it needs to know is in this table.

## pipeline_runs

- **Grain:** one row per thing that happened. **Append-only:** rows are never changed or deleted.
- **Key:** `run_id`, `simulated_date`, `event`.

| Column | Type | Meaning |
| --- | --- | --- |
| simulated_run | string | Which simulated fleet, for example `backtest_seed1` |
| simulated_date | date | The simulated day it is about |
| event | string | See below |
| run_id | string | The Airflow run that wrote the row |
| databricks_run_id | long | The Databricks job run, if there was one |
| recorded_at | timestamp | Real time, in UTC |
| details | string | For example which check stopped the pipeline |

| event | Meaning |
| --- | --- |
| delivered | All files of this day have landed |
| processed | The pipeline finished this day, up to gold and the frozen decision |
| gate_closed | The quality gate stopped the pipeline on this day |
| corrected | A corrected file for this day has landed |
| failed | Something else went wrong. See the Databricks run |
| trained | The model was retrained as of this day. The new version is only promoted if it is better |
| scored | Every flying engine has a prediction for this day |

## How the next step is chosen

Look at the first simulated day that isn't `processed`:

| Its newest event | Next step |
| --- | --- |
| none | Deliver its files |
| delivered | Process it |
| corrected | Process it again |
| failed | Process it again |
| gate_closed | Wait. Somebody has to send a corrected file first |

If every day is `processed`, the replay is finished.

A day only counts as `processed` once everything has been written down. If the pipeline is interrupted halfway, the day is simply run again. That is safe, because every step gives the same result when it is repeated.
