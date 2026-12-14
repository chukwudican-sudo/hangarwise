# Contract: fault log

The simulator damages some of its own data on purpose, then writes down exactly what it did. The quality checks are scored against this log. The pipeline never reads it, so it is stored with the truth data: `eval_truth.fault_log`.

Owner: simulator. Everything is simulated.

- **Grain:** one row per affected reading. Problems that touch a whole file or base have one row for every reading in it.
- **Key:** `fault_id`, `engine_lifecycle_id`, `cycle`.

| Column | Type | Meaning |
| --- | --- | --- |
| fault_id | string | One per injected problem, for example `stuck_sensor-003` |
| fault_type | string | See the table below |
| kind | string | `corruption` or `legitimate` |
| engine_lifecycle_id, cycle | string, int | The affected reading |
| sensor | string | The affected sensor, or empty if it isn't about one sensor |
| file | string | The landing file that holds the affected copy. Empty if the reading was held back |
| event_date | date | Simulated date of the reading |

A reading is never part of two problems, so a missed problem can't hide behind another one.

## Problem types

| fault_type | Kind | What is done to the data | Expected handling |
| --- | --- | --- | --- |
| duplicate_file | corruption | A file is delivered again under another name | Count and drop the copies |
| conflicting_duplicate | corruption | A reading arrives again later with different values | Keep the earliest, log the other |
| sensor_dropout | corruption | One sensor is empty for several flights | Flag, mask that sensor |
| stuck_sensor | corruption | One sensor repeats its last value for many flights. Only used on sensors that never do this naturally | Flag, mask that sensor |
| unit_drift | corruption | One base sends temperatures in kelvin instead of rankine for a day | Stop the pipeline |
| schema_drift | corruption | All regular files of one day carry a column nobody announced | Rescue the column, alert, continue |
| volume_anomaly | corruption | Most of one base's readings for a day never arrive | Stop the pipeline |
| late_arrival | legitimate | A reading arrives hours or days after the flight | Merge into place |
| out_of_order | legitimate | Two flights of one engine arrive in the wrong order | Order by cycle |

Two more legitimate events are part of the simulation itself and are found in `asset_events`: engine swaps and relocations to another base.

## Corrected files

`unit_drift` and `volume_anomaly` stop the pipeline until someone fixes the source. For each of them the simulator keeps a corrected file in `corrections/<fault_id>.json`, with the right values for every affected reading. It is only delivered when asked for, the way a supplier would re-send a bad file.
