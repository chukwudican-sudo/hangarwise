"""Send a simulated run to Databricks.

  python -m simulator.publish --name backtest_seed1 --days 7
  python -m simulator.publish --name backtest_seed1 --days 7 --check     only verify what is there

Landing files go to a volume, labels and truth become tables. Only what is known after the given
number of simulated days is sent, except for eval_truth, which nobody but the backtest can read.

Safe to run again: files that are already there are skipped, and tables are replaced as a whole.
"""

import argparse
import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound, PermissionDenied

from pipelines.workspace import (
    CATALOG,
    SqlError,
    identity_client,
    owner_client,
    read_env,
    run_sql,
)
from simulator.config import load_config
from simulator.labels import known_by
from simulator.landing import to_parquet
from simulator.run import OUTPUT

TRUTH_TABLES = ("lifecycle_truth", "official_test_rul", "fault_log")
COMMENT = "Synthetic augmentation of NASA C-MAPSS. Simulated, not real engines."


@dataclass
class Target:
    client: WorkspaceClient
    warehouse_id: str
    # "dev_" or "", the same prefix as in bundle/databricks.yml
    prefix: str

    def schema(self, name: str) -> str:
        return f"{CATALOG}.{self.prefix}{name}"

    def landing_folder(self, run: str) -> str:
        return f"/Volumes/{CATALOG}/{self.prefix}landing/files/{run}"


def landing_files(folder: Path, first_day: date, days: int) -> list[Path]:
    """Files that have arrived by the end of the given simulated day."""
    last = first_day + timedelta(days=days)
    chosen = []
    for path in sorted((folder / "landing").rglob("*.json")):
        day = next((p.removeprefix("date=") for p in path.parts if p.startswith("date=")), None)
        # A date folder holds the files that arrived on that date. History has no date.
        if day is None or date.fromisoformat(day) < last:
            chosen.append(path)
    return chosen


def _existing(client: WorkspaceClient, folder: str) -> dict[str, int]:
    """Every file below a volume folder, with its size."""
    found, waiting = {}, [folder]
    while waiting:
        try:
            for item in client.files.list_directory_contents(waiting.pop()):
                if item.is_directory:
                    waiting.append(item.path)
                else:
                    found[item.path] = item.file_size
        except NotFound:
            continue
    return found


def send_files(target: Target, folder: Path, files: list[Path]) -> tuple[int, int]:
    """Upload what is missing. Returns how many files were sent and how many were skipped."""
    base = target.landing_folder(folder.name)
    there = _existing(target.client, base)
    jobs = [(path, f"{base}/{path.relative_to(folder / 'landing')}") for path in files]
    todo = [(path, goal) for path, goal in jobs if there.get(goal) != path.stat().st_size]

    def send(job: tuple[Path, str]) -> None:
        path, goal = job
        target.client.files.upload(goal, io.BytesIO(path.read_bytes()), overwrite=True)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(send, todo))
    return len(todo), len(jobs) - len(todo)


def send_table(target: Target, schema: str, name: str, table: pd.DataFrame) -> None:
    """Replace a Delta table with this content, by way of a Parquet file."""
    full_schema = target.schema(schema)
    run_sql(
        target.client, target.warehouse_id, f"CREATE VOLUME IF NOT EXISTS {full_schema}.uploads"
    )
    path = f"/Volumes/{full_schema.replace('.', '/')}/uploads/{name}.parquet"
    target.client.files.upload(path, io.BytesIO(to_parquet(table)), overwrite=True)
    run_sql(
        target.client,
        target.warehouse_id,
        f"CREATE OR REPLACE TABLE {full_schema}.{name} COMMENT '{COMMENT}'"
        f" AS SELECT * FROM parquet.`{path}`",
    )


def tables_to_send(folder: Path, first_day: date, days: int) -> dict[tuple[str, str], pd.DataFrame]:
    labels, truth = folder / "labels", folder / "eval_truth"
    today = first_day + timedelta(days=days)
    return {
        ("labels", "training_labels"): pd.read_parquet(labels / "training_labels.parquet"),
        ("labels", "training_readings"): pd.read_parquet(labels / "training_readings.parquet"),
        # The file covers the whole simulation. Sending it all would tell the pipeline the future.
        ("labels", "observed_failures"): known_by(
            pd.read_parquet(labels / "observed_failures.parquet"), today
        ),
        **{
            ("eval_truth", name): pd.read_parquet(truth / f"{name}.parquet")
            for name in TRUTH_TABLES
        },
    }


def check(
    target: Target,
    env: dict[str, str],
    folder: Path,
    files: list[Path],
    tables: dict[tuple[str, str], pd.DataFrame],
) -> bool:
    """Compare Databricks with this computer, then test who can read what."""
    results: list[tuple[str, bool]] = []
    base = target.landing_folder(folder.name)
    expected_files = {
        f"{base}/{path.relative_to(folder / 'landing')}": path.stat().st_size for path in files
    }
    same = _existing(target.client, base) == expected_files
    results.append((f"landing: the same {len(files)} files, with the same sizes", same))

    def count(client: WorkspaceClient, name: str) -> int | str:
        try:
            return int(run_sql(client, target.warehouse_id, f"SELECT count(*) FROM {name}")[0][0])
        except (SqlError, PermissionDenied):
            return "refused"

    logins = {
        name: identity_client(env, name) for name in ("pipeline", "trainer", "backtest", "ci")
    }
    for (schema, name), table in tables.items():
        full, size = f"{target.schema(schema)}.{name}", len(table)
        answers = {"owner": count(target.client, full)}
        answers |= {login: count(client, full) for login, client in logins.items()}
        # The pipeline login makes the daily predictions, so it sees neither labels nor truth.
        expected = {"owner": size, "pipeline": "refused", "backtest": size, "ci": "refused"}
        expected["trainer"] = "refused" if schema == "eval_truth" else size
        results.append((f"{schema}.{name}: {answers}", answers == expected))

    def can_read_files(client: WorkspaceClient, path: str) -> bool:
        try:
            return len(client.files.download(path).contents.read()) > 0
        except (PermissionDenied, NotFound):
            return False

    first = next(iter(expected_files))
    truth_file = (
        f"/Volumes/{target.schema('eval_truth').replace('.', '/')}/uploads/fault_log.parquet"
    )
    for path, label, expected in (
        (first, "a landing file", {"pipeline": True, "backtest": True, "ci": False}),
        (truth_file, "the uploaded truth file", {"pipeline": False, "ci": False}),
    ):
        answers = {login: can_read_files(logins[login], path) for login in expected}
        results.append((f"who can open {label}: {answers}", answers == expected))

    for text, ok in results:
        print(("ok    " if ok else "WRONG ") + text)
    return all(ok for _, ok in results)


def main() -> int:
    parser = argparse.ArgumentParser(description="Send a simulated run to Databricks")
    parser.add_argument("--name", default="backtest_seed1", help="folder in data/sim")
    parser.add_argument("--days", type=int, default=7, help="simulated days to send")
    parser.add_argument("--target", choices=["dev", "prod"], default="dev")
    parser.add_argument("--check", action="store_true", help="only verify, send nothing")
    args = parser.parse_args()

    folder = OUTPUT / args.name
    manifest = json.loads((folder / "manifest.json").read_text())
    config = load_config()
    if manifest["config"] != config.fingerprint():
        parser.error("this run was made with other settings. Run simulator.run again first")
    env = read_env()
    client = owner_client(env)
    target = Target(
        client, next(iter(client.warehouses.list())).id, "dev_" if args.target == "dev" else ""
    )
    files = landing_files(folder, config.start_date, args.days)
    tables = tables_to_send(folder, config.start_date, args.days)
    if not args.check:
        sent, skipped = send_files(target, folder, files)
        print(f"landing files: {sent} sent, {skipped} already there")
        for (schema, name), table in tables.items():
            send_table(target, schema, name, table)
            print(f"{target.schema(schema)}.{name}: {len(table):,} rows")
    return 0 if check(target, env, folder, files, tables) else 1


if __name__ == "__main__":
    sys.exit(main())
