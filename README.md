# AssetIQ

**NASA C-MAPSS simulated engine data.** No real aircraft, airline or engine is involved.

A predictive-maintenance data platform for a simulated fleet of jet engines. It ingests sensor readings, cleans and models them in a lakehouse, predicts how many cycles each engine has left, and plans maintenance with an optimizer.

**Status: in progress.** Phase 1 of 9: project foundation and platform checks. There are no results to report yet.

## Run the tests

You need Python 3.12 and Java 17.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

The first run downloads the Delta Lake libraries for Spark, so it takes longer.

## Run Airflow

You need Docker. Copy `.env.example` to `.env` and fill it in, then:

```bash
docker compose --env-file .env -f airflow/docker-compose.yml up -d --build --wait
```

Open http://localhost:8090 and log in as `admin` with `AIRFLOW_ADMIN_PASSWORD` from `.env`. To stop it, run the same command with `stop` instead of `up -d --build --wait`.

## Read more

- [Platform check](docs/platform-check.md): what Databricks Free Edition was proved to do, and what wasn't
- [Design decisions](docs/adr/): why the project is built this way

## Data credit

NASA C-MAPSS turbofan engine degradation dataset: https://data.nasa.gov/dataset/c-mapss-aircraft-engine-simulator-data
