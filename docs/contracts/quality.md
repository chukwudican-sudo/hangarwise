# Contract: quality results

What every quality check found, on every run, including the runs where nothing was wrong.

Owner: pipeline. Schema: `assetiq.silver` (dev: `assetiq.dev_silver`). Written by `quality/`. **Freshness:** after each daily run.

## dq_results

- **Grain:** one row per check, arrival date and scope. **Key:** `arrival_date`, `check_name`, `scope`.
- Running a date again replaces that date's rows.

| Column | Type | Meaning |
| --- | --- | --- |
| arrival_date | date | The day that was checked |
| check_name | string | See below |
| scope | string | What was checked: `all`, or a base such as `YVR` |
| severity | string | `info`, `warn`, `quarantine` or `stop`. What happens if the check fails |
| passed | boolean | False if something was found |
| rows_checked | long | How many rows were looked at |
| rows_affected | long | How many rows had the problem |
| details | string | Short explanation in words |

## Checks

| check_name | Severity | Finds |
| --- | --- | --- |
| unreadable_rows | quarantine | Lines that can't be read |
| exact_duplicates | quarantine | The same reading delivered again |
| conflicting_duplicates | quarantine | The same reading with different values |
| unexpected_columns | warn | Columns nobody announced |
| sensor_dropout | warn | Empty sensor values |
| sensor_stuck | warn | A sensor that repeats one value for longer than a healthy one ever does |
| unknown_aircraft | stop | Readings from an aircraft or engine that isn't in `assets`, which the checks per base would miss |
| unit_drift | stop | Temperatures at one base that fit another unit |
| volume | stop | Far fewer readings from one base than its available aircraft should produce |

Late, out-of-order, relocated and swapped data is correct data and never fails a check. Two more rows per day only count things, with severity `info`, and always pass: `late_readings` and `replaced_rows` (rows replaced by a corrected file).

## The gate

If any check with severity `stop` fails, the run ends with an error and nothing after silver is updated. The next run repeats the check, so the gate opens by itself once corrected data has arrived.

## Scoring

`quality/score.py` compares these results with the simulator's fault log and writes `docs/data-quality-report.md`. That is an evaluation, so it may read the log. The checks themselves never do.
