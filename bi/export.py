"""Save everything the dashboards read as files: Parquet for Power BI, CSV for Tableau Public.

  python -m bi.export

Two reasons. Tableau Public can't connect to Databricks. And if Power BI can't either, it reads
these Parquet files instead, the fallback from the platform check. The files go to data/bi/ and are
never committed.

Reads with the login assetiq-reader, the same one Power BI uses, so it also proves that this login
can read all it needs.
"""

import pandas as pd

from pipelines.workspace import CATALOG, identity_client, owner_client, read_env, run_sql
from simulator.source import REPO

FOLDER = REPO / "data" / "bi"
GOLD = f"{CATALOG}.dev_gold"
# See docs/contracts/dashboards.md
TABLES = [
    "dim_date",
    "dim_base",
    "dim_scenario",
    "bi_aircraft",
    "fact_aircraft_day",
    "bi_flight_day",
    "bi_engine_health",
    "bi_sensor_trend",
    "bi_service_history",
    "fact_maintenance_plan",
    "fact_plan_capacity",
    "kpi_plan_daily",
    "fact_policy_result",
    "fact_policy_day",
    "bi_quality",
    "bi_pipeline_day",
    "bi_fault_score",
    "kpi_headline",
]
NUMBERS = {"INT": "Int64", "LONG": "Int64", "DOUBLE": "float64", "DECIMAL": "float64"}


def read_table(client, warehouse: str, name: str) -> pd.DataFrame:
    """A whole table, with its real types. Databricks sends every value as text."""
    catalog, schema = GOLD.split(".")
    columns = run_sql(
        client,
        warehouse,
        f"SELECT column_name, data_type FROM {catalog}.information_schema.columns"
        f" WHERE table_schema = '{schema}' AND table_name = '{name}' ORDER BY ordinal_position",
    )
    names = [row[0] for row in columns]
    table = pd.DataFrame(run_sql(client, warehouse, f"SELECT * FROM {GOLD}.{name}"), columns=names)
    for column, kind in columns:
        kind = kind.upper().split("(")[0]
        if kind in NUMBERS:
            table[column] = pd.to_numeric(table[column]).astype(NUMBERS[kind])
        elif kind == "BOOLEAN":
            table[column] = table[column].map({"true": True, "false": False}).astype("boolean")
        elif kind in ("DATE", "TIMESTAMP"):
            table[column] = pd.to_datetime(table[column]).dt.tz_localize(None)
        elif kind != "STRING":
            raise TypeError(f"{name}.{column} has a type this export doesn't know: {kind}")
    return table


def main() -> None:
    env = read_env()
    warehouse = next(iter(owner_client(env).warehouses.list())).id
    reader = identity_client(env, "reader")
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name in TABLES:
        table = read_table(reader, warehouse, name)
        (count,) = run_sql(reader, warehouse, f"SELECT count(*) FROM {GOLD}.{name}")[0]
        if len(table) != int(count):
            raise RuntimeError(f"{name}: {len(table)} rows arrived, {count} expected")
        table.to_parquet(FOLDER / f"{name}.parquet", index=False)
        table.to_csv(FOLDER / f"{name}.csv", index=False)
        print(f"{name:24} {len(table):>8,} rows")


if __name__ == "__main__":
    main()
