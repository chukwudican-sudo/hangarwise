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

## Data credit

NASA C-MAPSS turbofan engine degradation dataset: https://data.nasa.gov/dataset/c-mapss-aircraft-engine-simulator-data
