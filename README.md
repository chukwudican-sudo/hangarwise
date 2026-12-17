# Hangarwise

**NASA C-MAPSS simulated engine data.** No real aircraft, airline or engine is involved.

A predictive-maintenance data platform for a simulated fleet of jet engines. It ingests sensor readings, cleans and models them in a lakehouse, predicts how many cycles each engine has left, and plans maintenance with an optimizer.

**Status: in progress.** Done: the simulator, the data pipeline, Airflow, the model that predicts remaining life, the maintenance optimizer, the Power BI report and the Tableau workbook. Next: the public Tableau link, then benchmarks and polish.

## Run the tests

You need Python 3.12 and Java 17.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

The first run downloads the Delta Lake libraries for Spark, so it takes longer.

On a Mac, XGBoost also needs the OpenMP library: `brew install libomp`.

## How good are the predictions?

Tested once, on NASA's 707 official test engines, in flights and without any cap:

| | Model | Straight line on the sensors | No sensors |
| --- | --- | --- | --- |
| Typical error, all engines | **28.7** | 37.7 | 52.7 |
| Typical error, last 25 flights | **6.9** | 26.3 | 51.4 |
| Inside the predicted range (goal: 80%) | 80% | 81% | 83% |

The model isn't better everywhere. With more than 150 flights left, the straight line has the smaller error (40.6 against 46.4). The [full report](docs/official-test-report.md) comes from `python -m ml.official_test`, and the [model card](docs/model-card.md) explains the limits.

## Does planning with predictions help?

Three ways to decide when to swap an engine, tested on the same 20 simulated fleets of 240 aircraft over 90 days. All three were tuned on other engines first, and all three face the same engines, crews and spare parts. Averages per fleet, with made-up costs:

| | Fixed interval | Threshold rule | Optimizer |
| --- | --- | --- | --- |
| Engine failures | 12.3 | **0.3** | 1.4 |
| Aircraft-days on the ground | 1,260 | 787 | **749** |
| Flights of engine life thrown away | 25,146 | 4,377 | **2,849** |
| Cost, in made-up units | 58,634 | 29,853 | **28,131** |

- **Predictions make the big difference.** Against swapping every 140 flights, the optimizer has 89% fewer failures and costs 52% less (95% interval: 29,700 to 31,300 units less).
- **The optimizer adds a little on top.** It costs 6% less than simply swapping when the cautious estimate drops below 15 flights. In return it accepts about one more failure per fleet.
- **Retraining the model every week made no clear difference** in these 90 days.
- **The optimizer doesn't always win.** It beats the fixed interval under every cost and duration that was changed by ±50%. But if a failure cost half as much, the simple threshold rule would be 5% cheaper, and if spare engines came back faster or slower the difference isn't clear. Over 15 what-if scenarios with 1 to 5 crews and a faster or slower repair shop, the optimizer is clearly cheapest in 7, the threshold rule in 4 (by 1 to 3%), and 4 are too close to call. With one crew per base the threshold rule wins every time: there is little left to optimise beyond "most urgent first".

These are simulated outcomes under stated assumptions, not real savings. The [backtest report](docs/backtest-report.md) has every number with its interval, and comes from `python -m optimizer.backtest`.

## Simulate the fleet

```bash
python -m simulator.run
```

This downloads NASA's data (12 MB), then simulates 90 days of a synthetic fleet: 240 aircraft at 8 bases, with engines that wear out, get swapped, and sometimes fail. It takes a few seconds. The output goes to `data/sim/`, and the same seed always gives exactly the same files.

Every setting is an assumption and lives in `config/`. The data formats are described in `docs/contracts/`.

## Run the pipeline with Airflow

You need Docker and a Databricks workspace. Copy `.env.example` to `.env`, fill it in, and run `python -m pipelines.platform_check.identities` to create the limited logins. Deploy the jobs from `bundle/` with `databricks bundle deploy`. Then:

```bash
docker compose --env-file .env -f airflow/docker-compose.yml up -d --build --wait
```

Open http://localhost:8090 and log in as `admin` with `AIRFLOW_ADMIN_PASSWORD` from `.env`. Switch on the DAGs `replay`, `daily_pipeline`, `weekly_train` and `daily_plan`. The replay delivers one simulated day at a time, and the pipeline starts by itself when the files have landed. Predictions and maintenance plans follow.

If the quality gate closes, the run turns red and the replay waits. Start `resend_correction` to ask for a corrected file, and it carries on.

To stop Airflow, run the same command with `stop` instead of `up -d --build --wait`. It continues at the right day next time.

## Look at the dashboards

Five Power BI pages, and two of them again in Tableau for anyone with a browser (the public link comes once it is published). Both are written by a script and tested before anyone opens them, and both were checked by hand in the real programs. How to open and change them: [bi/README.md](bi/README.md).

Without Power BI: [all five pages as a PDF](bi/Hangarwise-report.pdf). The five headline numbers are the same in SQL, in the exported files, in the simulator's own records and in Power BI: [bi-reconciliation.md](docs/bi-reconciliation.md).

## Read more

- [Platform check](docs/platform-check.md): what Databricks Free Edition was proved to do, and what wasn't
- [Data profile](docs/data-profile.md): what is in NASA's data, and how the engines are split
- [Fleet load check](docs/fleet-load-check.md): whether the assumed crews and spares are a fair challenge
- [Data quality report](docs/data-quality-report.md): how many deliberate data problems the checks catch, and how often they are wrong
- [Model card](docs/model-card.md), [official test](docs/official-test-report.md) and [model selection](docs/model-selection.md)
- [Backtest](docs/backtest-report.md) and [tuning](docs/tuning-report.md) of the three maintenance policies
- [What if the assumptions are wrong?](docs/sensitivity-report.md) and [what if there were fewer crews?](docs/scenarios-report.md)
- [Design decisions](docs/adr/): why the project is built this way

Technical names (the Databricks catalog and logins, the Airflow and Docker names) use `assetiq`, the project's working name while it was built.

## Data credit

NASA C-MAPSS turbofan engine degradation dataset: https://data.nasa.gov/dataset/c-mapss-aircraft-engine-simulator-data

A. Saxena, K. Goebel, D. Simon and N. Eklund, "Damage Propagation Modeling for Aircraft Engine Run-to-Failure Simulation", PHM08, Denver, 2008.
