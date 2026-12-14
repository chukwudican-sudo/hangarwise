# AssetIQ

**NASA C-MAPSS simulated engine data.** No real aircraft, airline or engine is involved.

A predictive-maintenance data platform for a simulated fleet of jet engines. It ingests sensor readings, cleans and models them in a lakehouse, predicts how many cycles each engine has left, and plans maintenance with an optimizer.

**Status: in progress.** Phase 6 of 9 is done: the simulator, the data pipeline, Airflow, and the model that predicts remaining life. The maintenance optimizer and the dashboards come next.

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

Open http://localhost:8090 and log in as `admin` with `AIRFLOW_ADMIN_PASSWORD` from `.env`. Switch on the DAGs `replay` and `daily_pipeline`. The replay delivers one simulated day at a time, and the pipeline starts by itself when the files have landed.

If the quality gate closes, the run turns red and the replay waits. Start `resend_correction` to ask for a corrected file, and it carries on.

To stop Airflow, run the same command with `stop` instead of `up -d --build --wait`. It continues at the right day next time.

## Read more

- [Platform check](docs/platform-check.md): what Databricks Free Edition was proved to do, and what wasn't
- [Data profile](docs/data-profile.md): what is in NASA's data, and how the engines are split
- [Fleet load check](docs/fleet-load-check.md): whether the assumed crews and spares are a fair challenge
- [Data quality report](docs/data-quality-report.md): how many deliberate data problems the checks catch, and how often they are wrong
- [Model card](docs/model-card.md), [official test](docs/official-test-report.md) and [model selection](docs/model-selection.md)
- [Design decisions](docs/adr/): why the project is built this way

## Data credit

NASA C-MAPSS turbofan engine degradation dataset: https://data.nasa.gov/dataset/c-mapss-aircraft-engine-simulator-data

A. Saxena, K. Goebel, D. Simon and N. Eklund, "Damage Propagation Modeling for Aircraft Engine Run-to-Failure Simulation", PHM08, Denver, 2008.
