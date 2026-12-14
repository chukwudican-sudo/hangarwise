"""Measure how well the quality checks work, by comparing them with the simulator's fault log.

  python -m quality.score --tune     validation fleets: is there room around the limits?
  python -m quality.score            backtest fleets: the numbers for the report

This is an evaluation, so it may read the fault log. The checks themselves never do.

Every seed is run twice: once with problems, to see what is caught, and once clean, to see how often
the checks cry wolf. Results are saved after every run, so an interrupted run can be continued.
"""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
from pyspark.sql import SparkSession

from pipelines.bronze import READING_COLUMNS, load_bronze
from pipelines.daily import update_silver
from pipelines.layout import Layout
from pipelines.local_spark import local_spark
from pipelines.silver_assets import with_assets
from quality.checks import create_tables, evaluate, update_flags
from quality.limits import Limits, load_limits
from simulator.config import SimulationConfig, load_config
from simulator.faults import base_at_flight, load_faults
from simulator.policies import fixed_interval
from simulator.run import (
    DEFAULT_INTERVAL,
    Inputs,
    Simulation,
    load_inputs,
    run_simulation,
    write_simulation,
)
from simulator.source import REPO

KEY = ["engine_lifecycle_id", "cycle"]
REPORT = REPO / "docs" / "data-quality-report.md"
RESULTS = REPO / "docs" / "data-quality-results.json"
WORK = REPO / "data" / "quality"

# Shorter than the standard 90 days, so more different fleets can be tested in the same time.
DAYS = 30
SEEDS = range(101, 111)
# Enough stopping problems per fleet to give a rate. The standard run has only one of each.
STOPPING_PROBLEMS = 3


def fault_settings(config: SimulationConfig) -> dict[str, dict]:
    settings = load_faults()
    scale = config.days / 90
    for name in ("unit_drift", "volume_anomaly", "schema_drift"):
        settings[name]["count"] = STOPPING_PROBLEMS / scale if name != "schema_drift" else 1 / scale
    return settings


def keys(table: pd.DataFrame, columns: list[str]) -> set[tuple]:
    return set(table[columns].itertuples(index=False, name=None))


def run_fleet(
    spark: SparkSession, simulation: Simulation, inputs: Inputs, limits: Limits, name: str
) -> dict[str, pd.DataFrame]:
    """Send one simulated fleet through bronze, silver and the checks. Returns the silver tables."""
    folder = Path(tempfile.mkdtemp(prefix=f"{name}_", dir=WORK))
    layout = Layout(None, f"score_{name}_", str(folder / "landing"), str(folder / "checkpoints"))
    for layer in ("bronze", "silver"):
        spark.sql(f"DROP SCHEMA IF EXISTS {layout.schema(layer)} CASCADE")
        spark.sql(f"CREATE SCHEMA {layout.schema(layer)}")
    write_simulation(folder / "sim", inputs, simulation, {})
    shutil.move(folder / "sim" / "landing", folder / "landing")
    (folder / "landing" / "corrections").mkdir()

    config = simulation.world.config
    dates = [str(config.start_date + timedelta(days=n)) for n in range(config.days)]
    load_bronze(spark, layout, str(config.start_date))
    update_silver(spark, layout, *dates)
    create_tables(spark, layout)
    update_flags(spark, layout, limits, *dates)
    # Checking a day changes nothing, so several days can be checked at the same time.
    with ThreadPoolExecutor(max_workers=4) as pool:
        days = list(pool.map(lambda date: evaluate(spark, layout, date, limits), dates))

    names = ("sensor_readings", "quarantine", "sensor_flags")
    tables = {n: spark.table(layout.table("silver", n)).toPandas() for n in names}
    tables["dq_results"] = pd.DataFrame(
        [{"arrival_date": d} | vars(r) for d, found in zip(dates, days, strict=True) for r in found]
    )
    tables["joined"] = with_assets(
        spark.table(layout.table("silver", "sensor_readings")).select(
            *KEY, "aircraft_id", "event_time"
        ),
        spark.table(layout.table("silver", "assets")).withColumnRenamed(
            KEY[0], "found_lifecycle_id"
        ),
        ["found_lifecycle_id", "base"],
    ).toPandas()
    for layer in ("bronze", "silver"):
        spark.sql(f"DROP SCHEMA {layout.schema(layer)} CASCADE")
    shutil.rmtree(folder)
    return tables


def volume_shares(tables: dict[str, pd.DataFrame]) -> list[tuple[str, str, float]]:
    """For every base and day: readings received as a share of what was expected."""
    rows = tables["dq_results"].query("check_name == 'volume'")
    shares = []
    for row in rows.itertuples():
        got, expected = map(int, re.match(r"(\d+) readings, about (\d+)", row.details).groups())
        shares.append((row.scope, str(row.arrival_date), got / max(expected, 1)))
    return shares


def score(simulation: Simulation, tables: dict[str, pd.DataFrame]) -> dict:
    """Compare what was found with what was injected."""
    log, clean = simulation.delivery.log, simulation.clean
    results = tables["dq_results"].assign(day=lambda t: t["arrival_date"].astype(str))
    failed = results[~results["passed"]]
    flags = keys(tables["sensor_flags"], [*KEY, "sensor", "reason"])
    unused = keys(tables["quarantine"], [*KEY, "reason"])
    base = base_at_flight(clean, simulation.fleet.asset_events)
    where = clean[KEY].assign(base=base)
    log = log.merge(where, on=KEY) if len(log) else log.assign(base=[])

    stops = keys(failed, ["check_name", "scope", "day"])
    unknown_days = set(failed.loc[failed["check_name"] == "unexpected_columns", "day"])
    arrived = log["file"].str.extract(r"date=(\d{4}-\d\d-\d\d)")[0] if len(log) else None

    caught: dict[str, list[int]] = {}
    for (kind, _), rows in log.assign(arrived=arrived).groupby(["fault_type", "fault_id"]):
        first = rows.iloc[0]
        if kind == "duplicate_file":
            found = {(*k, "exact_duplicate") for k in keys(rows, KEY)} <= unused
        elif kind == "conflicting_duplicate":
            found = {(*k, "conflicting_duplicate") for k in keys(rows, KEY)} <= unused
        elif kind in ("sensor_dropout", "stuck_sensor"):
            reason = "dropout" if kind == "sensor_dropout" else "stuck"
            found = {(*k, reason) for k in keys(rows, [*KEY, "sensor"])} <= flags
        elif kind in ("unit_drift", "volume_anomaly"):
            check = "unit_drift" if kind == "unit_drift" else "volume"
            found = (check, first["base"], str(first["event_date"])) in stops
        elif kind == "schema_drift":
            found = first["arrived"] in unknown_days
        else:
            continue
        hits = caught.setdefault(kind, [0, 0])
        hits[0] += bool(found)
        hits[1] += 1

    # Wrong alarms: anything reported that the log doesn't explain.
    logged = {kind: keys(log[log["fault_type"] == kind], KEY) for kind in set(log["fault_type"])}
    base_days = {
        kind: {(r.base, str(r.event_date)) for r in log[log["fault_type"] == kind].itertuples()}
        for kind in ("unit_drift", "volume_anomaly")
    }
    sensor_key = [*KEY, "sensor"]
    damaged = log[log["fault_type"].isin(["sensor_dropout", "stuck_sensor"])]
    extra_flags = {(a, b, c) for a, b, c, _ in flags} - keys(damaged, sensor_key)
    stuck_flags = {(a, b, c) for a, b, c, reason in flags if reason == "stuck"} - extra_flags
    wrong = {
        "readings_quarantined": sum(
            (life, cycle)
            not in logged.get("duplicate_file", set()) | logged.get("conflicting_duplicate", set())
            for life, cycle, _ in unused
        ),
        "values_flagged": len(extra_flags),
        # A healthy value right before or after a stuck stretch can be the same by chance. Nobody
        # could tell those apart, so count how many of the extra flags are of that kind.
        "values_flagged_beside_stuck": sum(
            (life, cycle - 1, sensor) in stuck_flags or (life, cycle + 1, sensor) in stuck_flags
            for life, cycle, sensor in extra_flags
        ),
        "base_days_stopped": sum(
            (scope, day)
            not in base_days["unit_drift" if check == "unit_drift" else "volume_anomaly"]
            for check, scope, day in stops
            if check in ("unit_drift", "volume")
        )
        + sum(check == "unknown_aircraft" for check, _, _ in stops),
    }
    checked = {
        "readings": len(clean),
        "base_days": int(results["check_name"].isin(["unit_drift", "volume"]).sum()),
    }

    # Awkward but correct data: is it in silver, unchanged, and not in quarantine?
    silver = tables["sensor_readings"].merge(clean, on=KEY, suffixes=("", "_clean"))
    same = pd.Series(True, index=silver.index)
    for name in READING_COLUMNS:
        if name not in KEY:
            same &= silver[name] == silver[f"{name}_clean"]
    right = keys(silver[same], KEY) - {(life, cycle) for life, cycle, _ in unused}
    handled = {}
    for kind in ("late_arrival", "out_of_order"):
        rows = keys(log[log["fault_type"] == kind], KEY)
        handled[kind] = [len(rows & right), len(rows)]
    joined = tables["joined"].merge(where, on=KEY, suffixes=("", "_true"))
    moved = simulation.fleet.asset_events.query("change == 'relocated'")["aircraft_id"]
    for name, rows in (
        ("engine_swap", joined[~joined["engine_lifecycle_id"].str.endswith("-L01")]),
        ("relocation", joined[joined["aircraft_id"].isin(moved)]),
    ):
        good = (rows["found_lifecycle_id"] == rows["engine_lifecycle_id"]) & (
            rows["base"] == rows["base_true"]
        )
        handled[name] = [int(good.sum()), len(rows)]
    return {"caught": caught, "wrong": wrong, "checked": checked, "handled": handled}


def code_version() -> str:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=REPO, capture_output=True, text=True, check=True
        ).stdout.strip()

    dirty = git("status", "--porcelain", "--", "quality", "pipelines", "simulator", "config")
    return git("rev-parse", "--short", "HEAD") + (" + uncommitted changes" if dirty else "")


def total(runs: list[dict], part: str) -> dict[str, list[int]]:
    sums: dict[str, list[int]] = {}
    for run in runs:
        for name, (good, count) in run[part].items():
            both = sums.setdefault(name, [0, 0])
            both[0] += good
            both[1] += count
    return dict(sorted(sums.items()))


def percent(good: int, count: int) -> str:
    return f"{100 * good / count:.1f}%" if count else "none tested"


def write_report(saved: dict) -> None:
    runs = list(saved["runs"].values())
    faulty = [r["score"] for r in runs if not r["clean"]]
    clean = [r["score"] for r in runs if r["clean"]]
    lines = [
        "# Data quality report",
        "",
        "Synthetic fleet built on NASA C-MAPSS simulated engine data. The problems were added on"
        " purpose, so it is known exactly what should be found.",
        "",
        "This file is generated by `python -m quality.score`. Don't edit it by hand.",
        "",
        f"- Fleets: {len(faulty)} with problems and {len(clean)} without, {DAYS} days each, built"
        " from backtest engines",
        f"- Limits: `config/quality.yaml`, chosen on validation fleets. Code version"
        f" `{saved['code']}`, run on {saved['ran_at']}",
        "",
        "## Corruptions: how many were caught",
        "",
        "A problem only counts as caught if **every** reading it touched was handled.",
        "",
        "| Problem | Caught | Injected | Rate |",
        "| --- | --- | --- | --- |",
    ]
    for name, (good, count) in total(faulty, "caught").items():
        lines.append(f"| {name} | {good} | {count} | {percent(good, count)} |")
    lines += [
        "",
        "## False alarms",
        "",
        "| What was wrongly reported | Fleets without problems | Fleets with problems |",
        "| --- | --- | --- |",
    ]
    for name, unit, text in (
        ("readings_quarantined", "readings", "Good readings quarantined"),
        ("values_flagged", "readings", "Good sensor values flagged (per reading)"),
        ("base_days_stopped", "base_days", "Pipeline stopped for nothing (per base-day check)"),
    ):
        cells = []
        for group in (clean, faulty):
            wrong = sum(r["wrong"][name] for r in group)
            count = sum(r["checked"][unit] for r in group)
            cells.append(f"{wrong:,} of {count:,}")
        lines.append(f"| {text} | {cells[0]} | {cells[1]} |")
    extra = sum(r["wrong"]["values_flagged"] for r in faulty)
    beside = sum(r["wrong"]["values_flagged_beside_stuck"] for r in faulty)
    if extra:
        lines += [
            "",
            f"{beside} of the {extra} wrongly flagged values sit right next to a real stuck stretch"
            " and hold the same value by chance. From the data alone, those can't be told apart.",
        ]
    lines += [
        "",
        "## Awkward but correct data: how much was handled right",
        "",
        "Right means: in silver, unchanged, joined to the right engine and base, and not in"
        " quarantine.",
        "",
        "| Event | Right | Readings | Rate |",
        "| --- | --- | --- | --- |",
    ]
    for name, (good, count) in total(faulty, "handled").items():
        lines.append(f"| {name} | {good:,} | {count:,} | {percent(good, count)} |")
    lines += [
        "",
        "## What these numbers don't say",
        "",
        "- The checks were written for exactly these kinds of problems, and those are easy to"
        " see: a whole day in the wrong unit, or 70% of a day missing. Real problems can be smaller"
        " or different, and would be harder to catch.",
        "- A stuck sensor is only recognised after"
        f" {load_limits().stuck_after_flights} equal values. Until then its values are used.",
        "- Sensors that repeat values by themselves can't be checked for being stuck. See"
        " `docs/data-profile.md`.",
    ]
    REPORT.write_text("\n".join(lines) + "\n")


def tune(spark: SparkSession, inputs: Inputs, limits: Limits, config: SimulationConfig) -> None:
    """Print how far healthy and damaged days are from the limits, on validation fleets."""
    healthy, damaged = [], []
    for seed in range(201, 206):
        simulation = run_simulation(
            inputs,
            config,
            seed,
            "validation",
            fixed_interval(DEFAULT_INTERVAL),
            fault_settings(config),
        )
        tables = run_fleet(spark, simulation, inputs, limits, f"tune{seed}")
        base = base_at_flight(simulation.clean, simulation.fleet.asset_events)
        log = simulation.delivery.log.merge(simulation.clean[KEY].assign(base=base), on=KEY)
        bad = log[log["fault_type"] == "volume_anomaly"]
        bad_days = {(r.base, str(r.event_date)) for r in bad.itertuples()}
        for scope, day, share in volume_shares(tables):
            (damaged if (scope, day) in bad_days else healthy).append(share)
        print(f"seed {seed}: {score(simulation, tables)}", flush=True)
    print(f"healthy base-days: {len(healthy)}, lowest share {min(healthy):.2f}")
    print(f"damaged base-days: {len(damaged)}, highest share {max(damaged):.2f}")
    print(f"limit in config: {limits.volume_min_share}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Score the quality checks")
    parser.add_argument("--tune", action="store_true", help="look at validation fleets only")
    parser.add_argument("--fresh", action="store_true", help="forget earlier results")
    args = parser.parse_args()

    # Every run gets its own folder, so leftovers of a stopped run can't get in the way.
    WORK.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run_", dir=WORK))
    inputs, limits = load_inputs(), load_limits()
    config = replace(load_config(), days=DAYS)
    # Twenty fleets in one process need more than the default memory.
    spark = local_spark(work / "spark", "assetiq-quality-score", cores=4, memory="4g")
    spark.sparkContext.setLogLevel("ERROR")
    if args.tune:
        tune(spark, inputs, limits, config)
        return

    version = code_version()
    saved = json.loads(RESULTS.read_text()) if RESULTS.exists() and not args.fresh else {}
    if saved.get("code") != version:
        # Results from different code must not be mixed in one table.
        saved = {"code": version, "ran_at": f"{datetime.now(UTC):%Y-%m-%d}", "runs": {}}
    for seed in SEEDS:
        for clean in (False, True):
            name = f"s{seed}_{'clean' if clean else 'faulty'}"
            if name in saved["runs"]:
                continue
            simulation = run_simulation(
                inputs,
                config,
                seed,
                "backtest",
                fixed_interval(DEFAULT_INTERVAL),
                {} if clean else fault_settings(config),
            )
            tables = run_fleet(spark, simulation, inputs, limits, name)
            saved["runs"][name] = {"clean": clean, "score": score(simulation, tables)}
            RESULTS.write_text(json.dumps(saved, indent=2) + "\n")
            print(name, saved["runs"][name]["score"], flush=True)
    write_report(saved)
    print(f"wrote {REPORT.relative_to(REPO)}")


if __name__ == "__main__":
    main()
