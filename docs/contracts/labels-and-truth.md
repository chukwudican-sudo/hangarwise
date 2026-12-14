# Contract: labels and truth

Three datasets say when engines fail. They are kept apart, because mixing them up would let the model see the answers.

Owner: simulator. Everything is simulated.

| Dataset | Who may read it | Databricks schema |
| --- | --- | --- |
| training_labels, training_readings | Training and model evaluation | `labels` |
| observed_failures | Weekly retraining, up to the current simulated date | `labels` |
| eval_truth tables | The backtest and the final evaluation. Nothing else | `eval_truth` |

Scoring reads none of them.

## labels.training_labels

Life length of NASA's train and validation engines.

- **Grain:** one row per engine life. **Key:** `engine_lifecycle_id`.

| Column | Type | Meaning |
| --- | --- | --- |
| engine_lifecycle_id | string | `HIST-FD001-001` |
| engine_model | string | Fictional model name, one per NASA subset |
| partition | string | `train` or `validation`. Never `backtest` |
| failure_cycle | int | The cycle in which the engine failed |

## labels.training_readings

The sensor records of the same engines, unchanged from NASA. Same columns as `readings/` in `landing.md`, without `aircraft_id` and `engine_serial`, plus `partition`.

- **Grain:** one row per flight. **Key:** `engine_lifecycle_id`, `cycle`.
- `event_time` is made up, at two flights a day. All of it is before the simulation starts.

## labels.observed_failures

Engine lives that have ended in the simulated fleet, as they become known.

- **Grain:** one row per ended engine life. **Key:** `engine_lifecycle_id`.

| Column | Type | Meaning |
| --- | --- | --- |
| engine_lifecycle_id, aircraft_id, engine_model | string | Which engine life |
| ended_at | timestamp | When the engine failed or was taken off |
| known_date | date | The first simulated date on which a job may use this row |
| cycles | int | Flights completed by then |
| failed | boolean | True: it really failed. False: it was swapped early |
| right_censored | boolean | The opposite of `failed`. The real failure point was never seen |

**Right-censored rows are not failure labels.** An engine swapped at cycle 180 would have failed some time later, but nobody knows when. Ordinary training must leave these rows out.

## eval_truth.lifecycle_truth

Every engine life prepared for the simulated fleet, including those that never get used.

- **Grain:** one row per prepared engine life. **Key:** `engine_lifecycle_id`.

| Column | Type | Meaning |
| --- | --- | --- |
| engine_lifecycle_id, aircraft_id | string | Which engine life |
| install_number | int | 1 for the engine installed at the start, then 2, 3 and so on |
| subset, unit | string, int | The NASA engine it was copied from |
| start_cycle | int | Flights already done when the simulation starts. 0 for later engines |
| failure_cycle | int | The cycle in which it fails if nobody swaps it first |

## eval_truth.official_test_rul

NASA's answers for the official test engines, used once for the final model metrics.

- **Grain:** one row per test engine. **Key:** `subset`, `unit`. **Value:** `true_rul`, cycles left after the last record.

## eval_truth.fault_log

Which problems were added to the landing files, and where. See `fault-log.md`.
