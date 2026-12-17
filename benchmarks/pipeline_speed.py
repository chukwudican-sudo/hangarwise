"""Benchmark 5: how long a simulated day takes from landing files to gold, on Databricks.

  python -m benchmarks.pipeline_speed      writes docs/benchmarks/pipeline-speed.json

Nothing is run again. The times come from the real 90-day replay: the logbook says when a day's
files had landed and when gold was finished (`dev_gold.pipeline_runs`), Databricks says how long
each job ran, and gold says how many flights each day had.
"""

from statistics import median

import pandas as pd

from benchmarks.results import context, save
from pipelines.workspace import CATALOG, owner_client, read_env, run_sql

NAME = "pipeline-speed"
RUN = "backtest_seed1"
LOGBOOK = f"{CATALOG}.dev_gold.pipeline_runs"
FLIGHTS = f"{CATALOG}.dev_gold.fact_engine_cycle"
# Events after which a day's files are complete: the first delivery, or a corrected file.
LANDED = ("delivered", "corrected")


def days(events: pd.DataFrame) -> list[dict]:
    """One row per processed day: when its files had landed, when gold was done, which job did it.

    A day the quality gate stopped is measured from the corrected file on. The time it waited for
    the correction is kept apart, because a person had to send it.
    """
    rows = []
    for day, group in events.sort_values("recorded_at").groupby("simulated_date"):
        processed = group[group["event"] == "processed"]
        if processed.empty:
            continue
        done = processed.iloc[0]
        before = group[group["recorded_at"] <= done["recorded_at"]]
        landed = before[before["event"].isin(LANDED)]["recorded_at"].max()
        delivered = before[before["event"] == "delivered"]["recorded_at"].min()
        stopped = (before["event"] == "gate_closed").any()
        rows.append(
            {
                "date": str(day)[:10],
                "landing_to_gold_s": (done["recorded_at"] - landed).total_seconds(),
                "waited_for_correction_s": (landed - delivered).total_seconds() if stopped else 0,
                "databricks_run_id": int(done["databricks_run_id"]),
            }
        )
    return rows


def spread(values: list[float]) -> dict[str, float]:
    return {"median": median(values), "min": min(values), "max": max(values)}


def summary(rows: list[dict]) -> dict:
    """Middle value and range of each measure, over the days the gate let through first time."""
    normal = [row for row in rows if not row["waited_for_correction_s"]]
    work = sum(row["execution_s"] for row in rows)
    return {
        "days": len(rows),
        "days_stopped_by_the_gate": len(rows) - len(normal),
        **{
            key: spread([row[key] for row in normal])
            for key in ("landing_to_gold_s", "job_s", "setup_s", "execution_s", "flights")
        },
        "flights_per_second_of_work": sum(row["flights"] for row in rows) / work,
    }


def main() -> None:
    now = context("python -m benchmarks.pipeline_speed")
    now["machine"] = "Databricks Free Edition, serverless jobs, read from this Mac"
    env = read_env()
    client = owner_client(env)
    warehouse = next(iter(client.warehouses.list())).id
    columns = ["simulated_date", "event", "databricks_run_id", "recorded_at"]
    events = pd.DataFrame(
        run_sql(
            client,
            warehouse,
            f"SELECT {', '.join(columns)} FROM {LOGBOOK} WHERE simulated_run = '{RUN}'",
        ),
        columns=columns,
    )
    events["recorded_at"] = pd.to_datetime(events["recorded_at"])
    flights = dict(
        run_sql(client, warehouse, f"SELECT date_key, count(*) FROM {FLIGHTS} GROUP BY date_key")
    )
    rows = days(events)
    for row in rows:
        # Databricks' own record of the job: start-up, the work itself, and the whole run.
        run = client.jobs.get_run(row["databricks_run_id"])
        row["job_s"] = run.run_duration / 1000
        row["setup_s"] = run.setup_duration / 1000
        row["execution_s"] = run.execution_duration / 1000
        row["flights"] = int(flights.get(row["date"].replace("-", ""), 0))
    save(NAME, {"context": now, "run": RUN, "summary": summary(rows), "days": rows})
    print(summary(rows))


if __name__ == "__main__":
    main()
