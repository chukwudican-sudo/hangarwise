# Contract: what the dashboards read

Simulated data: a synthetic augmentation of NASA C-MAPSS. Costs are made up.

Power BI imports these tables and views from `assetiq.dev_gold` with the login `assetiq-reader`, which can read gold and nothing else. Tableau Public can't connect to Databricks, so it gets the same rows as files from `bi/export.py`. **Freshness:** on refresh. The replay is finished, so nothing changes any more.

## Dimensions

`dim_date`, `dim_base`, `dim_scenario` from `gold.md` and `plans.md`, and `bi_aircraft`: one row per aircraft with its tail number, operator and engine model. Every relationship goes one way, from a dimension to a fact.

## Facts and views

| Name | Grain | Used for |
| --- | --- | --- |
| fact_aircraft_day | aircraft and day | Availability |
| bi_flight_day | day and base | Flights, late readings |
| bi_engine_health | flying engine and evening | Health bands, due within 7 and 30 days, the predicted range, the reasons |
| bi_sensor_trend | engine, flight and sensor | Sensor trends. Six of the fourteen sensors, simulated days only |
| bi_service_history | maintenance event | Failures, planned swaps, repairs |
| fact_maintenance_plan | evening, scenario, aircraft | The plan |
| fact_plan_capacity | evening, scenario, base and coming day | Crews at work and planned, spares left |
| kpi_plan_daily | evening, scenario and base | Status of every plan, fallbacks |
| fact_policy_result | scenario, policy and simulated fleet | The comparison, average and spread |
| fact_policy_day | scenario, policy, day and base | The comparison day by day, for the fleet in the replay |
| bi_quality | day, check and place | Check results, after corrections |
| bi_pipeline_day | simulated day | When each step finished, and whether the gate closed |
| bi_fault_score | kind of injected problem | Caught out of injected, from the data quality report |

## The five headline numbers

Defined once, in `sql/kpi_headline.sql`, over the whole replay. Power BI, the exported files and the simulator must show the same ones.

| Number | Meaning |
| --- | --- |
| Availability | Share of aircraft-days on which the aircraft could fly, judged at noon |
| Failures | Engines that failed before they were swapped |
| Planned swaps | Swaps started on schedule |
| Flights | Flights in the simulated days |
| Late readings | Share of readings that arrived more than an hour and a minute after the flight |
