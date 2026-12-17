"""From which fleet size on does Spark pay off? The same work in Spark and in pandas.

  python -m benchmarks.spark_vs_pandas                    all sizes, writes docs/benchmarks/
  python -m benchmarks.spark_vs_pandas --sizes 100 1000   only some sizes, added to the results

Every run starts a fresh program. The two take turns, so that a busy moment on the computer doesn't
only hurt one of them. A run that needs more memory than the budget is stopped, and that counts as
a result. An interrupted benchmark continues where it stopped.
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

from benchmarks.fleet import make_fleet
from benchmarks.measure import GB, measure
from benchmarks.results import WORK, context, load, save
from benchmarks.settings import load_settings, models
from pipelines.local_spark import use_java_17
from simulator.partitions import load_partitions, only
from simulator.run import load_inputs
from simulator.source import REPO

NAME = "spark-vs-pandas"
SIZES = (100, 1_000, 10_000, 50_000)
REPEATS = 3
ENGINES = {"pandas": "benchmarks.in_pandas", "spark": "benchmarks.in_spark"}
BUDGET = 6 * GB
LIMIT_S = 1_800


def fleet_folder(size: int) -> Path:
    """Landing files for this many engines. Made once, always the same."""
    folder = WORK / f"fleet_{size}"
    if not (folder / "fleet.json").exists():
        print(f"making a fleet of {size:,} engines", flush=True)
        inputs = load_inputs()
        train = only(inputs.engines, "train", load_partitions())
        make_fleet(folder, train, models(), load_settings()[1], size)
    return folder


def waiting(runs: list[dict], sizes: list[int]) -> list[tuple[int, int, str]]:
    """What still has to run: (size, repeat, engine). One failure per size and engine is enough."""
    done = {(r["engines"], r["repeat"], r["engine"]) for r in runs}
    gave_up = {(r["engines"], r["engine"]) for r in runs if r["outcome"] != "ok"}
    return [
        (size, repeat, engine)
        for size in sizes
        for repeat in range(1, REPEATS + 1)
        for engine in ENGINES
        if (size, repeat, engine) not in done and (size, engine) not in gave_up
    ]


def run_once(size: int, repeat: int, engine: str) -> dict:
    folder, output = fleet_folder(size), WORK / "output"
    if output.exists():
        shutil.rmtree(output)
    command = [sys.executable, "-m", ENGINES[engine], str(folder), str(output)]
    result = measure(command, BUDGET, LIMIT_S, cwd=REPO)
    shutil.rmtree(output, ignore_errors=True)
    if result.outcome == "failed":
        raise RuntimeError(f"{engine} with {size} engines crashed: {result.details}")
    return {
        "engine": engine,
        "engines": size,
        "repeat": repeat,
        "outcome": result.outcome,
        "seconds": round(result.seconds, 2),
        "peak_gb": round(result.peak_bytes / GB, 2),
        "steps": {name: round(seconds, 2) for name, seconds in result.steps.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Spark against pandas")
    parser.add_argument("--sizes", type=int, nargs="+", default=list(SIZES))
    sizes = parser.parse_args().sizes
    now = context("python -m benchmarks.spark_vs_pandas")
    results = load(NAME)
    if results and results["context"]["commit"] != now["commit"]:
        results = None
    results = results or {"context": now, "budget_gb": BUDGET / GB, "fleets": {}, "runs": []}
    use_java_17()
    while todo := waiting(results["runs"], sizes):
        size, repeat, engine = todo[0]
        folder = fleet_folder(size)
        if str(size) not in results["fleets"]:
            results["fleets"][str(size)] = json.loads((folder / "fleet.json").read_text())
        run = run_once(size, repeat, engine)
        results["runs"].append(run)
        save(NAME, results)
        print(
            f"{size:>7,} engines  {engine:6}  {run['outcome']:11}"
            f" {run['seconds']:8.1f} s {run['peak_gb']:6.2f} GB",
            flush=True,
        )


if __name__ == "__main__":
    main()
