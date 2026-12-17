"""Benchmark 4: does clustering, with OPTIMIZE, make the dashboards' queries cheaper on Databricks?

  python -m benchmarks.clustering           writes docs/benchmarks/clustering.json
  python -m benchmarks.clustering --keep    leaves the copy on Databricks afterwards

The gold tables are small: the biggest, engine_features, is one file of about 25 MB, so every query
reads that file whatever its layout. The question only means something on a bigger table. So the
benchmark puts 50 copies of engine_features in a schema of its own (every copy's engines get their
own id) and fills it one simulated day at a time, as the pipeline does. Then it runs two queries of
the kind the dashboards send, before and after OPTIMIZE:

  one engine    the engine page: one engine's features over time
  one day       the whole fleet on one simulated day

The copy is clustered by (engine_lifecycle_id, event_time), like gold. Databricks' query history
says how many files each query read and how many it could skip without reading. That doesn't depend
on how busy the shared compute is. Times are given too, as the middle of five runs.
"""

import argparse
import time
import uuid
from statistics import median

from databricks.sdk.service.sql import QueryFilter

from benchmarks.results import context, save
from pipelines.workspace import CATALOG, SqlError, execute, owner_client, read_env, run_sql

NAME = "clustering"
SOURCE = f"{CATALOG}.dev_gold.engine_features"
SCHEMA = f"{CATALOG}.dev_benchmarks"
TABLE = f"{SCHEMA}.engine_features_copies"
COPIES = 50
REPEATS = 5
FIRST_DAY, DAYS = "2026-01-01", 90
# One day per run, spread over the 90 days, and another engine in each run.
QUERY_DAYS = ("2026-01-20", "2026-02-05", "2026-02-15", "2026-03-01", "2026-03-20")


def queries(table: str, engine: str, day: str, tag: str) -> dict[str, str]:
    """The tag goes into every answer, so Databricks can't hand back an answer it saved earlier.
    A condition that is always true wasn't enough: it is simplified away, and the cache matched."""
    return {
        "one engine": (
            f"SELECT '{tag}' AS tag, cycle, event_time, sensor_02_z FROM {table}"
            f" WHERE engine_lifecycle_id = '{engine}' ORDER BY cycle"
        ),
        "one day": (
            f"SELECT '{tag}' AS tag, aircraft_id, count(*) FROM {table}"
            f" WHERE event_time >= '{day}'"
            f" AND event_time < date_add('{day}', 1) GROUP BY aircraft_id"
        ),
    }


def spread_out(names: list[str], count: int) -> list[str]:
    """count names evenly spaced through the sorted list: different engines, different copies."""
    ordered = sorted(names)
    return [ordered[i * len(ordered) // count] for i in range(count)]


def fill(sql) -> None:
    """The copy, appended one day at a time. Automatic compaction is off, so "before" is the
    layout as appended and only OPTIMIZE changes it."""
    sql(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    sql(
        f"CREATE OR REPLACE TABLE {TABLE} CLUSTER BY (engine_lifecycle_id, event_time)"
        " TBLPROPERTIES ('delta.autoOptimize.autoCompact' = 'false')"
        f" AS SELECT * FROM {SOURCE} WHERE false"
    )
    copies = (
        "SELECT concat(f.engine_lifecycle_id, '#', c.id) AS engine_lifecycle_id,"
        f" f.* EXCEPT (engine_lifecycle_id) FROM {SOURCE} f CROSS JOIN range({COPIES}) c"
    )
    # Day 1 brings each engine's history with it, as in the replay. Then one day at a time.
    sql(f"INSERT INTO {TABLE} BY NAME {copies} WHERE f.event_time < date_add('{FIRST_DAY}', 1)")
    for day in range(1, DAYS):
        sql(
            f"INSERT INTO {TABLE} BY NAME {copies}"
            f" WHERE f.event_time >= date_add('{FIRST_DAY}', {day})"
            f" AND f.event_time < date_add('{FIRST_DAY}', {day + 1})"
        )


def layout(client, warehouse: str, table: str) -> dict:
    statement_id, rows = execute(client, warehouse, f"DESCRIBE DETAIL {table}")
    columns = client.statement_execution.get_statement(statement_id).manifest.schema.columns
    names = [column.name for column in columns]
    detail = dict(zip(names, rows[0], strict=True))
    return {"files": int(detail["numFiles"]), "bytes": int(detail["sizeInBytes"])}


def history(client, statement_ids: list[str]) -> list[dict]:
    """What Databricks recorded about each query. The history needs a moment to fill in."""
    for _ in range(60):
        found = (
            client.query_history.list(
                filter_by=QueryFilter(statement_ids=statement_ids), include_metrics=True
            ).res
            or []
        )
        # Only final records: before that, the counts can still say 0.
        done = [q for q in found if q.is_final and q.metrics]
        if len(done) == len(statement_ids):
            break
        time.sleep(10)
    else:
        raise TimeoutError("the query history didn't fill in within 10 minutes")
    order = {statement_id: i for i, statement_id in enumerate(statement_ids)}
    return [
        {
            "total_ms": q.metrics.total_time_ms,
            "read_files": q.metrics.read_files_count,
            "skipped_files": q.metrics.pruned_files_count or 0,
            "read_bytes": q.metrics.read_bytes,
            "rows_read": q.metrics.rows_read_count,
            "from_result_cache": bool(q.metrics.result_from_cache),
        }
        for q in sorted(done, key=lambda q: order[q.query_id])
    ]


def measure(client, warehouse: str, table: str) -> dict:
    names = [
        row[0]
        for row in run_sql(client, warehouse, f"SELECT DISTINCT engine_lifecycle_id FROM {table}")
    ]
    engines = spread_out(names, REPEATS)
    ids: dict[str, list[str]] = {}
    for engine, day in zip(engines, QUERY_DAYS, strict=True):
        for name, text in queries(table, engine, day, uuid.uuid4().hex).items():
            ids.setdefault(name, []).append(execute(client, warehouse, text)[0])
    result = {"layout": layout(client, warehouse, table), "engines": engines, "queries": {}}
    for name, statement_ids in ids.items():
        runs = history(client, statement_ids)
        if any(run["from_result_cache"] for run in runs):
            raise RuntimeError(f"{name} on {table}: an answer came from the result cache")
        result["queries"][name] = {
            "runs": runs,
            "middle_ms": median(run["total_ms"] for run in runs),
        }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--keep", action="store_true")
    keep = parser.parse_args().keep
    now = context("python -m benchmarks.clustering")
    now["machine"] = "Databricks Free Edition, the 2X-Small serverless SQL warehouse"
    client = owner_client(read_env())
    warehouse = next(iter(client.warehouses.list())).id

    def sql(statement: str) -> list:
        return run_sql(client, warehouse, statement)

    # The real gold table first, at the size the project really has.
    (source_rows,) = sql(f"SELECT count(*) FROM {SOURCE}")[0]
    gold = measure(client, warehouse, SOURCE)
    try:
        fill(sql)
        (rows,) = sql(f"SELECT count(*) FROM {TABLE}")[0]
        if int(rows) != COPIES * int(source_rows):
            raise RuntimeError(f"the copy has {rows} rows, {COPIES * int(source_rows)} expected")
        before = measure(client, warehouse, TABLE)
        sql(f"OPTIMIZE {TABLE}")
        after = measure(client, warehouse, TABLE)
    finally:
        if not keep:
            try:
                sql(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
            except SqlError as error:
                print(f"couldn't remove {SCHEMA}: {error}")
    save(
        NAME,
        {
            "context": now,
            "gold": gold,
            "copies": COPIES,
            "rows": int(rows),
            "days": list(QUERY_DAYS),
            "before": before,
            "after": after,
        },
    )
    for name in before["queries"]:
        b, a = before["queries"][name], after["queries"][name]
        print(name, b["runs"][0]["read_files"], "->", a["runs"][0]["read_files"], "files;",
              b["middle_ms"], "->", a["middle_ms"], "ms")  # fmt: skip


if __name__ == "__main__":
    main()
