# Contract: bronze

Every line that ever landed, exactly as it arrived. Nothing is cleaned, changed or removed here. Simulated data: a synthetic augmentation of NASA C-MAPSS.

Owner: pipeline. Schema: `assetiq.bronze` (dev: `assetiq.dev_bronze`). Written by `pipelines/bronze.py`. Append-only.

**Freshness:** every landed file is loaded by the next daily run.

**Loaded once:** a checkpoint remembers which files were loaded, so running the job again adds nothing.

## bronze_sensor_readings

- **Grain:** one row per line per file. A reading that was delivered twice is here twice.
- **Key:** `source_file`, `raw`.

| Column | Type | Meaning |
| --- | --- | --- |
| raw | string | The line as it arrived |
| feed | string | `readings`, `history` or `corrections` |
| source_file | string | Path below the landing folder |
| arrival_time | timestamp | When the file landed, taken from its name. For `history`: the start of the simulation |
| arrival_date | date | The day whose run loads this row. A file that lands at midnight belongs to the day that just ended |
| event_time | timestamp | When the flight ended. Empty if the line can't be read |
| _rescued_data | string | Columns that aren't in the contract, as JSON. The whole line if it can't be read. Empty if all is well |

## bronze_asset_events and bronze_maintenance_events

The same columns, without `feed`. One row per event. `arrival_date` is the date in the folder name.

## Corrected files

When a supplier re-sends bad data, it lands in `corrections/date=2026-02-24/corrections_20260224T0600Z.json`, in the same format as `readings/`. The folder is what marks it as a correction.
