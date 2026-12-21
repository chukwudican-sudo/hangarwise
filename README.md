# Hangarwise

**Hangarwise — predictive maintenance data platform.** NASA C-MAPSS simulated engine data: no real aircraft, airline or engine is involved.

**See it:** [the fleet overview and the policy comparison on Tableau Public](https://public.tableau.com/app/profile/chukwudi.ndubuisi/viz/Hangarwise/Fleetoverview), interactive in any browser, and [all five Power BI pages as a PDF](bi/Hangarwise-report.pdf). A short video will follow.

Hangarwise is a predictive-maintenance data platform for a simulated fleet of 240 aircraft. Sensor readings land every hour, a Spark pipeline on Databricks cleans them and stops when the data can't be trusted, a model predicts how many flights each engine has left as a cautious range, and an optimizer plans engine swaps within crew, hangar and spare-engine limits. On 20 simulated fleets, planning with the predictions had 89% fewer engine failures and cost 52% less than a tuned fixed interval. A simple rule on the same predictions came close, and the optimizer doesn't win everywhere. All of it runs on free tools: Databricks Free Edition, Airflow in Docker, Power BI Desktop and Tableau Public.

**Status:** everything is built and tested, up to the dashboards and the benchmarks. Still to come: the video.

**Run it:** `pip install -r requirements-dev.txt`, then `pytest` and `python -m simulator.run` (Python 3.12 and Java 17). The full pipeline also needs Docker and a Databricks workspace: see [Run it yourself](#run-it-yourself).

## How it fits together

```mermaid
flowchart LR
  sim["Fleet simulator<br/>NASA replay, synthetic copies,<br/>deliberate data problems"] --> land["Landing files<br/>Unity Catalog volume"]
  land --> bronze["Bronze<br/>raw lines"]
  bronze --> silver["Silver<br/>types, units, duplicates,<br/>MERGE, quarantine"]
  silver --> gate{"Quality gate"}
  gate -- "passes" --> gold["Gold<br/>features, star schema,<br/>frozen daily decisions"]
  gate -- "stops" --> wait["Alert, wait for<br/>a corrected file"]
  gold --> model["Remaining-life model<br/>XGBoost P10, P50, P90<br/>MLflow champion"]
  model --> planner["Maintenance planner<br/>OR-Tools CP-SAT"]
  planner --> gold
  gold --> bi["Power BI and Tableau"]
```

- **Airflow** runs every step on a simulated clock kept in a logbook table, so a crash or the daily quota never loses the position.
- **Databricks Free Edition** runs the Spark jobs, deployed as an Asset Bundle. The same code runs on a laptop with local Spark and Delta, which is how the tests run.
- **Unity Catalog** keeps the answers (when each engine really fails) behind a separate login that only the backtest uses.

## Results (simulated)

Three ways to decide when to swap an engine, tested on the same 20 simulated fleets of 240 aircraft over 90 days. All three were tuned on other engines first, and all three face the same engines, crews and spare parts. Averages per fleet ± one standard deviation between fleets; costs are made-up units.

| | Fixed interval | Threshold rule | Optimizer |
| --- | --- | --- | --- |
| Engine failures | 12.3 ± 3.3 | **0.3 ± 1.1** | 1.4 ± 1.3 |
| Aircraft-days on the ground | 1,260 ± 24 | 787 ± 25 | **749 ± 31** |
| Flights of engine life thrown away | 25,146 ± 1,287 | 4,377 ± 197 | **2,849 ± 259** |
| Aircraft available | 94.2% ± 0.1% | 96.4% ± 0.1% | **96.5% ± 0.1%** |
| Cost | 58,634 ± 1,352 | 29,853 ± 917 | **28,131 ± 1,344** |

- **Predictions make the big difference.** Against swapping every 140 flights, the optimizer has 89% fewer failures and costs 52% less: 30,504 units less per fleet (95% interval: 29,719 to 31,288).
- **A simple threshold rule came close on cost.** The optimizer costs only 6% less than simply swapping when the cautious estimate drops below 15 flights (1,722 units per fleet, 95% interval: 1,272 to 2,172), and in return has about one more failure per fleet.
- **Retraining the model every week made no clear difference** in these 90 days.
- **The optimizer doesn't always win.** It beats the fixed interval under every cost and duration that was changed by ±50%. But if a failure cost half as much, the simple threshold rule would be 5% cheaper, and if spare engines came back faster or slower the difference isn't clear. Over 15 what-if scenarios with 1 to 5 crews and a faster or slower repair shop, the optimizer is clearly cheapest in 7, the threshold rule in 4 (by 1 to 3%), and 4 are too close to call. With one crew per base the threshold rule wins every time: there is little left to optimise beyond "most urgent first".

These are simulated outcomes under stated assumptions, not real savings. The [backtest report](docs/backtest-report.md) has every number with its interval, and comes from `python -m optimizer.backtest`.

## How good are the predictions?

Tested once, on NASA's 707 official test engines, in flights and without any cap:

| | Model | Straight line on the sensors | No sensors |
| --- | --- | --- | --- |
| Typical error, all engines | **28.7** | 37.7 | 52.7 |
| Typical error, last 25 flights | **6.9** | 26.3 | 51.4 |
| Inside the predicted range (goal: 80%) | 80% | 81% | 83% |

The model isn't better everywhere. With more than 150 flights left, the straight line has the smaller error (40.6 against 46.4). The [full report](docs/official-test-report.md) comes from `python -m ml.official_test`, and the [model card](docs/model-card.md) explains the limits.

## How bad data and leakage are kept out

**Bad data is caught, and nothing disappears quietly.** The simulator damages the data on purpose and keeps a log, so every check can be scored. In 10 test fleets with problems, all 300 deliberate problems were caught: duplicates, conflicting duplicates, sensor dropouts, stuck sensors, unit drift, schema drift and missing volume. No good reading was quarantined, 3 of 135,496 good sensor values were wrongly flagged (right next to a real stuck stretch), and in 10 fleets without problems the pipeline never stopped for nothing (0 of 4,800 checks). Late, out-of-order, swapped and relocated data was handled right every time. Every dropped, quarantined or masked reading is counted. [Data quality report](docs/data-quality-report.md).

**No answer leaks into the model or the plans:**

- NASA's engines are split into train, validation and backtest groups before any synthetic copy is made, so no copy of an engine crosses groups.
- Features only use flights up to the moment of the prediction, and a test fails if one reads the future.
- Training reads only the labels known on its simulated date. Scoring reads no labels. The real failure points sit behind a login that only the backtest uses.
- Every day's decision is frozen as it was made. Late data updates today's tables but never rewrites a past decision, so the backtest judges each plan only on what was known then.
- NASA's official test engines were used once, after the last model choice. A script refuses to score any other model on them.

## How fast is it?

Measured, and published whichever way it came out. [All benchmarks](docs/benchmarks.md).

- **Spark against pandas:** on one laptop, pandas is faster up to 10,000 engines (37 s against 89 s). At 50,000 engines pandas went over its 6 GB memory budget, and Spark took 6.7 minutes.
- **One new day against a full rebuild:** a new day takes about 29 s. Rebuilding all 90 days takes 16.4 minutes, 10.9 s per day.
- **The planner:** a 30-day plan for a base with 960 aircraft takes 0.15 s, and every plan was proved the best possible.
- **On Databricks:** a simulated day goes from its landing files to gold in 2.6 minutes (middle value of 90 days).
- **Clustering:** at the project's real size the biggest gold table is one 25 MB file, so its layout can't matter. On a copy with 50 times the data, clustering by engine and OPTIMIZE cut what an engine query reads 6 times, but a one-day query read 17 times more than with the day-by-day layout.

## Run it yourself

### The tests

You need Python 3.12 and Java 17.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

The first run downloads the Delta Lake libraries for Spark, so it takes longer. On a Mac, XGBoost also needs the OpenMP library: `brew install libomp`.

### The fleet

```bash
python -m simulator.run
```

This downloads NASA's data (12 MB), then simulates 90 days of a synthetic fleet: 240 aircraft at 8 bases, with engines that wear out, get swapped, and sometimes fail. It takes a few seconds. The output goes to `data/sim/`, and the same seed always gives exactly the same files.

Every setting is an assumption and lives in `config/`. The data formats are described in `docs/contracts/`.

### The pipeline, with Airflow and Databricks

You need Docker and a Databricks workspace. Copy `.env.example` to `.env`, fill it in, and run `python -m pipelines.platform_check.identities` to create the limited logins. Deploy the jobs from `bundle/` with `databricks bundle deploy`. Then:

```bash
docker compose --env-file .env -f airflow/docker-compose.yml up -d --build --wait
```

Open http://localhost:8090 and log in as `admin` with `AIRFLOW_ADMIN_PASSWORD` from `.env`. Switch on the DAGs `replay`, `daily_pipeline`, `weekly_train` and `daily_plan`. The replay delivers one simulated day at a time, and the pipeline starts by itself when the files have landed. Predictions and maintenance plans follow.

If the quality gate closes, the run turns red and the replay waits. Start `resend_correction` to ask for a corrected file, and it carries on.

To stop Airflow, run the same command with `stop` instead of `up -d --build --wait`. It continues at the right day next time.

### The dashboards

Five Power BI pages, and two of them again in Tableau, [published on Tableau Public](https://public.tableau.com/app/profile/chukwudi.ndubuisi/viz/Hangarwise/Fleetoverview). Both are written by a script and tested before anyone opens them, and both were checked by hand in the real programs. How to open and change them: [bi/README.md](bi/README.md). The five headline numbers are the same in SQL, in the exported files, in the simulator's own records and in Power BI: [bi-reconciliation.md](docs/bi-reconciliation.md).

## Design decisions

Each one is a short record of what was chosen, what else was possible, and why.

1. [Run on Databricks Free Edition, with local Spark as the backup](docs/adr/0001-databricks-free-edition.md)
2. [Run Airflow in Docker with LocalExecutor](docs/adr/0002-airflow-local-executor.md)
3. [Pin versions to match Databricks environment version 5](docs/adr/0003-pinned-versions.md)
4. [Keep dev and prod apart by name, in one catalog](docs/adr/0004-dev-and-prod-in-one-catalog.md)
5. [Lock the truth data behind a separate login](docs/adr/0005-separate-logins-for-truth-data.md)
6. [Split the engines before making any synthetic copy](docs/adr/0006-split-before-copying.md)
7. [A service is an engine swap, and every policy faces the same luck](docs/adr/0007-maintenance-model-and-same-luck.md)
8. [Damage the data on purpose, and keep a log](docs/adr/0008-deliberate-data-problems.md)
9. [Store raw lines in bronze and parse them in our own code](docs/adr/0009-raw-lines-and-one-parser.md)
10. [Stop the pipeline when the data can't be trusted](docs/adr/0010-quality-gate.md)
11. [Freeze what was known on each day](docs/adr/0011-frozen-decisions.md)
12. [A star schema with readable keys](docs/adr/0012-star-schema.md)
13. [Keep the simulated clock in a logbook table](docs/adr/0013-clock-in-a-logbook.md)
14. [Calibrate the range on noisy simulated fleets](docs/adr/0014-range-from-a-noisy-fleet.md)
15. [Use NASA's official test engines once](docs/adr/0015-one-final-exam.md)
16. [One plan per base, checked by separate code](docs/adr/0016-plan-per-base-and-check-twice.md)
17. [How the three policies are compared](docs/adr/0017-a-fair-comparison.md)
18. [Dashboards written as code](docs/adr/0018-dashboards-as-code.md)

## Read more

- [Platform check](docs/platform-check.md): what Databricks Free Edition was proved to do, and what wasn't
- [Data profile](docs/data-profile.md): what is in NASA's data, and how the engines are split
- [Fleet load check](docs/fleet-load-check.md): whether the assumed crews and spares are a fair challenge
- [Model card](docs/model-card.md) and [model selection](docs/model-selection.md)
- [Tuning](docs/tuning-report.md) of the three maintenance policies, [what if the assumptions are wrong?](docs/sensitivity-report.md) and [what if there were fewer crews?](docs/scenarios-report.md)

Technical names (the Databricks catalog and logins, the Airflow and Docker names) use `assetiq`, the project's working name while it was built.

## Data credit

NASA C-MAPSS turbofan engine degradation dataset: https://data.nasa.gov/dataset/c-mapss-aircraft-engine-simulator-data

A. Saxena, K. Goebel, D. Simon and N. Eklund, "Damage Propagation Modeling for Aircraft Engine Run-to-Failure Simulation", PHM08, Denver, 2008.

## License

The code is under the MIT license: see [LICENSE](LICENSE). NASA's data isn't part of the repo; it is downloaded when you run the simulator.
