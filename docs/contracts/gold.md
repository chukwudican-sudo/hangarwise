# Contract: gold

Tables for the model and for Power BI. Simulated data: a synthetic augmentation of NASA C-MAPSS.

Owner: pipeline. Schema: `assetiq.gold` (dev: `assetiq.dev_gold`). **Freshness:** after each daily run, and only if the quality gate is open.

**Safe to rerun:** running any date again leaves every table the same. Tables are clustered by engine and date.

## engine_features

What the model sees: the health of one engine after one flight.

- **Grain:** one row per flight. **Key:** `engine_lifecycle_id`, `cycle`.
- **Only looks back.** A row uses this flight and earlier flights of the same engine life. Never a later one, and never another life.

| Column | Type | Meaning |
| --- | --- | --- |
| engine_lifecycle_id, aircraft_id, engine_model | string | Which engine life |
| cycle | int | Flights since installation. Also the time since the last swap |
| event_time | timestamp | End of the flight |
| regime | int | Flying condition, 0 to 5 |
| `<sensor>_z` | double | Difference from a healthy train engine in the same flying condition, in units of normal variation |
| `<sensor>_mean_5`, `_mean_20` | double | Average of `_z` over the last 5 and 20 flights |
| `<sensor>_sd_20` | double | Spread of `_z` over the last 20 flights |
| `<sensor>_slope_20` | double | Trend of `_z` per flight over the last 20 flights |
| masked_values | int | Sensor values left out of the last 20 flights because they were flagged |
| first_arrival_date | date | The day this flight first arrived |

`<sensor>` is one of the sensors that change on a healthy engine in every model: see `pipelines/features.py`. An empty value means there was nothing to calculate with. It is never filled in.

## decision_snapshot

What was known about every engine on the evening of one simulated day. Decisions are judged on this, not on what came to light later.

- **Grain:** one row per installed engine and day. **Key:** `snapshot_date`, `engine_lifecycle_id`.
- **Written once.** A day that exists is never changed or written again, also not by a backfill.

| Column | Type | Meaning |
| --- | --- | --- |
| snapshot_date | date | The simulated day |
| engine_lifecycle_id, aircraft_id, engine_model, base | string | Which engine, and where it was |
| status | string | `flying`, or `failed` while it waits for a repair |
| last_cycle | int | The last flight that had arrived by then. 0 for an engine that hasn't flown yet |
| flights_per_day | double | This aircraft's average per flying day, over the last 28 days |
| all feature columns | | From `engine_features`, using only readings that had arrived by then |

## Facts

| Table | Grain | Key |
| --- | --- | --- |
| fact_engine_cycle | One finished flight | `engine_lifecycle_id`, `cycle` |
| fact_maintenance_event | One failure, swap start or swap end | `event_id` |
| fact_aircraft_day | One aircraft on one day: `available`, `waiting` for a repair, or `in_hangar`, judged at noon | `aircraft_id`, `date_key` |
| fact_dq_check | One quality check on one day for one scope | `date_key`, `check_name`, `scope` |
| fact_rul_prediction | One prediction for one engine on one day. Filled from phase 6 | `date_key`, `engine_lifecycle_id`, `model_version` |
| fact_maintenance_plan | One planned swap in one day's plan. Filled from phase 7 | `date_key`, `scenario_key`, `aircraft_id` |

Every fact has `date_key` (int, `20260105`) and, where it applies, `engine_key` and `base_key`. Each of them finds exactly one row in its dimension.

## Dimensions

| Table | Grain | Key | Holds |
| --- | --- | --- | --- |
| dim_engine | One engine life on one aircraft at one base | `engine_key` | IDs, operator, engine model, install time, validity period |
| dim_date | One calendar day | `date_key` | Date, week, month, simulated day number |
| dim_base | One base | `base_key` | Code, city, latitude, longitude, engine model |
| dim_scenario | One what-if setting. Filled from phase 7 | `scenario_key` | Crews per base, shop days |

`dim_engine` is Type 2. A new engine or a new base makes a new row. Facts point to the row that was valid at the time of the event.

## KPI views

Defined in `sql/`, one file per view. Power BI reads these for its headline numbers.

| View | One row per | Holds |
| --- | --- | --- |
| kpi_fleet_daily | day and base | Aircraft, how many were available, availability in percent |
| kpi_maintenance_daily | day and base | Failures, planned swaps started, repairs started |
| kpi_data_health | day | Checks run, checks failed, rows affected |
| kpi_headline | (one row) | Availability, failures, planned swaps, flights, share of readings that arrived late |
