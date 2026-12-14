# Contract: source data and what is learned from it

Source: NASA C-MAPSS turbofan simulation, https://data.nasa.gov/dataset/c-mapss-aircraft-engine-simulator-data. The engines are simulated. The download is checked against a fixed SHA-256, kept in `data/` and never committed.

Owner: simulator. Refresh: only if NASA's file changes, which the checksum would reveal.

## config/partitions.csv

Which partition every original training engine belongs to. Written once by `simulator/partitions.py`, before any synthetic copy exists, and never edited by hand.

- **Grain:** one row per original engine. **Key:** `subset`, `unit`.

| Column | Type | Meaning |
| --- | --- | --- |
| subset | string | FD001 to FD004 |
| unit | int | NASA's engine number inside the subset |
| partition | string | `train`, `validation` or `backtest` |

Every synthetic engine stays in the partition of the engine it was copied from. The official test engines are not in this file. They are a fourth group, used once at the end.

## config/sensor_stats.csv

How much each sensor normally varies. Learned from the **train** partition only, using the first 30% of each engine's life, before wear shows.

- **Grain:** one row per subset, flying condition and sensor. **Key:** `subset`, `regime`, `sensor`.

| Column | Type | Meaning |
| --- | --- | --- |
| subset | string | FD001 to FD004 |
| regime | int | Flying condition, 0 to 5 |
| sensor | string | `sensor_01` to `sensor_21` |
| mean | double | Average healthy value |
| within_sd | double | Typical flight-to-flight noise of one engine |
| between_sd | double | Typical difference between one healthy engine and another |

## config/sensor_runs.csv

How long a healthy sensor can repeat the same value by itself. Learned from the **train** partition only. A stuck-sensor rule must not go off below this.

- **Grain:** one row per subset and sensor. **Key:** `subset`, `sensor`.

| Column | Type | Meaning |
| --- | --- | --- |
| subset | string | FD001 to FD004 |
| sensor | string | `sensor_01` to `sensor_21` |
| distinct_values | int | Number of different values seen |
| longest_run | int | Most flights in a row with exactly the same value |
