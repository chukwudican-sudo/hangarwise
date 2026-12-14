# Contract: training data and predictions

Simulated data: a synthetic augmentation of NASA C-MAPSS. Predictions are about simulated engines and must never be used for real ones.

## labels.training_features

The features of NASA's train and validation engines, made by the same code as the fleet's features.

Owner: pipeline. Written by `ml/training_data.py`. Refresh: only when the feature code changes.

- **Grain:** one row per flight. **Key:** `engine_lifecycle_id`, `cycle`.

| Column | Type | Meaning |
| --- | --- | --- |
| engine_lifecycle_id, engine_model | string | `HIST-FD001-001` and its model |
| source_engine | string | The NASA engine it comes from. Two simulated engines can share one |
| partition | string | `train`, `validation`, or `calibration`: validation engines flown as noisy simulated fleets. Never `backtest` |
| cycle | int | Flights since installation |
| all feature columns | | See `engine_features` in `gold.md` |
| rul | int | Flights left until failure. 0 on the last flight. Not capped |

## gold.fact_rul_prediction

How long every installed engine is expected to last, as seen on the evening of one simulated day.

Owner: pipeline. Written by `ml/score.py`, from `decision_snapshot`. **Freshness:** after each daily run.

- **Grain:** one prediction per engine, day and model version. **Key:** `date_key`, `engine_lifecycle_id`, `model_version`.
- **Written once** per day and model version, like the snapshot it is based on.

| Column | Type | Meaning |
| --- | --- | --- |
| date_key | int | The simulated day, for example 20260105 |
| engine_lifecycle_id, engine_key, base_key | string | Which engine, and where it was |
| model_version | int | Version in the model registry |
| last_cycle | int | Flights done when the prediction was made |
| rul_p10 | double | Cautious estimate: about 1 in 10 engines lasts shorter than this. The planner uses it |
| rul_p50 | double | Middle estimate |
| rul_p90 | double | Optimistic estimate |
| rul_point | double | Single best estimate |
| days_p10, days_p50 | double | The same in days, using this aircraft's flights per day |
| health_band | string | `act now`, `watch` or `healthy`, from `days_p10` |
| reason_1 to reason_3 | string | The sensors that moved this prediction most |

P10 is never above P50, P50 never above P90, and nothing is below zero.

Failed engines that wait for a repair get no prediction.
