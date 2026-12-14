# Contract: silver

Clean, typed tables with one row per real thing. Simulated data: a synthetic augmentation of NASA C-MAPSS.

Owner: pipeline. Schema: `assetiq.silver` (dev: `assetiq.dev_silver`). **Freshness:** after each daily run.

**Safe to rerun:** running any arrival date again leaves every table exactly the same.

## sensor_readings

- **Grain:** one row per finished flight. **Key:** `engine_lifecycle_id`, `cycle`.
- Written with MERGE, so late and out-of-order readings end up in the right place.

| Column | Type | Meaning |
| --- | --- | --- |
| aircraft_id, engine_serial, engine_lifecycle_id | string | See `landing.md` |
| cycle | int | Flights since this engine was installed |
| event_time | timestamp | End of the flight |
| setting_1 to setting_3, sensor_01 to sensor_21 | double | As delivered. A missing value stays empty and is never filled in |
| arrival_time | timestamp | When the row that was kept arrived |
| first_arrival_time | timestamp | When this reading was first seen, in any version |
| first_arrival_date | date | The day whose run checks this reading: the earliest `arrival_date` of any version |
| source_file | string | Where the row that was kept came from |
| corrected | boolean | True if a corrected file replaced the first version |

**Which row is kept when a reading arrives more than once:**

1. A row from `corrections` beats any other row.
2. Otherwise the earliest arrival wins. On a tie, the file name that sorts first wins.

## quarantine

Rows that were not used, and why. Nothing disappears without a row here.

- **Grain:** one row per unused bronze row. **Key:** `source_file`, `raw`.

| Column | Type | Meaning |
| --- | --- | --- |
| engine_lifecycle_id, cycle | string, int | Which reading, if the line could be read |
| reason | string | `exact_duplicate`, `conflicting_duplicate`, `replaced_by_correction` or `unreadable` |
| source_file, raw | string | The unused row |
| kept_file | string | Where the row that was used instead came from |
| arrival_date | date | The run in which it arrived |

## sensor_flags

Sensors that can't be trusted for some flights. Gold leaves these values out.

- **Grain:** one row per reading and untrusted sensor. **Key:** `engine_lifecycle_id`, `cycle`, `sensor`.

| Column | Type | Meaning |
| --- | --- | --- |
| engine_lifecycle_id, cycle, sensor | string, int, string | What can't be trusted |
| reason | string | `dropout` or `stuck` |

## assets

Which engine was on which aircraft, at which base, and when. A Type 2 dimension: a change closes the old row and opens a new one.

- **Grain:** one row per aircraft and period. **Key:** `aircraft_id`, `valid_from`.

| Column | Type | Meaning |
| --- | --- | --- |
| aircraft_id, tail_number, operator, engine_model, base | string | The aircraft and where it is based |
| engine_serial, engine_lifecycle_id | string | Empty while no engine is installed |
| engine_install_time | timestamp | When this engine was installed |
| valid_from | timestamp | Start of the period, included |
| valid_to | timestamp | End of the period, not included. Empty for the current row |
| is_current | boolean | True for the current row |

Periods of one aircraft never overlap and leave no gaps. Join on `event_time >= valid_from` and before `valid_to`.

## maintenance_events

The events from `landing.md`, typed, one row per `event_id`.
