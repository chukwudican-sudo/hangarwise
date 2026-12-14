# Contract: landing files

What the fleet simulator delivers to the platform, as JSON lines. Everything is simulated: a synthetic augmentation of NASA C-MAPSS.

Owner: simulator. Location: the `landing` volume on Databricks, or `data/sim/<run>/landing/` locally.

**These files never contain the answer.** No failure point, no remaining life, no name of the NASA engine a reading was copied from, and no mark on a faulty row. A test checks this.

## Three IDs

| Column | What it identifies |
| --- | --- |
| aircraft_id | The aircraft. Never changes |
| engine_serial | The physical engine. It can be repaired and fly again on another aircraft |
| engine_lifecycle_id | One stay of one engine on one aircraft, from installation to removal. Cycles restart at 1 |

## Times

| Time | Meaning |
| --- | --- |
| event_time | When the flight ended, or when the event happened. UTC |
| arrival time | When the file landed. Taken from the file name, not from the row |

## readings/

One file per hour with at least one reading: `readings/date=2026-01-05/readings_20260105T1300Z.json`. The name holds the arrival time, which is the end of the hour. File names can have an ending such as `_b`, so always read the time by position.

- **Grain:** one row per finished flight. **Key:** `engine_lifecycle_id`, `cycle`.
- **Freshness:** normally within an hour of the flight. Late rows are expected.

| Column | Type | Meaning |
| --- | --- | --- |
| aircraft_id, engine_serial, engine_lifecycle_id | string | See above |
| cycle | int | Flights since this engine was installed, starting at 1 |
| event_time | timestamp | End of the flight |
| setting_1 to setting_3 | double | Flying condition: altitude (1000 ft), speed (Mach), throttle resolver angle |
| sensor_01 to sensor_21 | double | Sensor values. Names and units are in `config/sensors.yaml` |

What can be wrong with a row or a file is listed in `fault-log.md`.

## history/

The same columns as `readings/`, for flights before the simulation starts. Delivered once, as one file per base. Event times are in the past on purpose, so these rows must not be counted as late.

## asset_events/

One file per day: `asset_events/date=2026-01-05/asset_events.json`. Each row is the full state of one aircraft after a change, ready for a Type 2 dimension.

- **Grain:** one row per aircraft and change. **Key:** `event_id`.

| Column | Type | Meaning |
| --- | --- | --- |
| event_id | string | Unique |
| event_time | timestamp | When the new state starts |
| change | string | `initial`, `engine_removed`, `engine_installed` or `relocated` |
| aircraft_id, tail_number, operator, engine_model, base | string | The aircraft and where it is based |
| engine_serial, engine_lifecycle_id | string | Empty while no engine is installed |
| engine_install_time | timestamp | When this engine was installed. Empty while none is |

## maintenance_events/

One file per day: `maintenance_events/date=2026-01-05/maintenance_events.json`.

- **Grain:** one row per event. **Key:** `event_id`.

| Column | Type | Meaning |
| --- | --- | --- |
| event_id | string | Unique |
| event_time | timestamp | When it happened |
| event_type | string | `failure`, `swap_started` or `swap_completed` |
| reason | string | `planned` or `failure` |
| aircraft_id, base | string | Where |
| engine_serial, engine_lifecycle_id | string | The engine that failed, came off, or went on |
| cycles | int | Flights done by that engine at that moment |
