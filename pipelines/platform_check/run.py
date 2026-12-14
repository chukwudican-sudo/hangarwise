"""Run the platform checks and write docs/platform-check.md.

  python -m pipelines.platform_check.run                 run what hasn't passed yet
  python -m pipelines.platform_check.run --fresh         start over with new tables and files
  python -m pipelines.platform_check.run --only 3 5      run just these checks
  python -m pipelines.platform_check.run --cleanup       delete the temporary test schemas

Results are saved after every check. If the daily Databricks quota runs out, run the same command
the next day: checks that already passed are skipped.
"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime

from pipelines.platform_check import checks
from pipelines.platform_check.helpers import (
    REPO,
    SCHEMA,
    TRUTH_SCHEMA,
    Context,
    owner_client,
    read_env,
    run_sql,
    scrub,
)
from pipelines.platform_check.report import write_report

RESULTS = REPO / "docs" / "platform-check-results.json"

# In running order. Check 7 can only be partly proved until Power BI is set up.
CHECKS = {
    "6": checks.check_bundle,
    "2": checks.check_volume,
    "3": checks.check_auto_loader,
    "4": checks.check_models,
    "5": checks.check_identities,
    "1": checks.check_airflow,
    "7": checks.check_bi,
    "packages": checks.check_packages,
}


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def code_version() -> str:
    """The commit the checks ran from, so every result can be traced to exact code."""
    changed = git("status", "--porcelain", "--", "pipelines", "bundle", "airflow")
    return git("rev-parse", "--short", "HEAD") + (" + uncommitted changes" if changed else "")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the platform checks")
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--only", nargs="+", choices=list(CHECKS))
    parser.add_argument("--cleanup", action="store_true")
    args = parser.parse_args()

    env = read_env()
    owner = owner_client(env)
    warehouse_id = next(iter(owner.warehouses.list())).id

    if args.cleanup:
        for schema in (SCHEMA, TRUTH_SCHEMA):
            run_sql(owner, warehouse_id, f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            print(f"deleted {schema}")
        return 0

    now = datetime.now(UTC)
    saved = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    if args.fresh or not saved:
        saved = {"tag": now.strftime("%Y%m%d_%H%M%S"), "checks": {}}
    ctx = Context(owner=owner, warehouse_id=warehouse_id, env=env, tag=saved["tag"])
    checks.prepare(ctx)

    for number, check in CHECKS.items():
        if args.only and number not in args.only:
            continue
        done = saved["checks"].get(number, {}).get("status") in ("passed", "partial")
        if done and not args.only:
            print(f"check {number}: already passed, skipped")
            continue
        print(f"check {number}: running {check.__name__} ...", flush=True)
        started = datetime.now(UTC)
        try:
            outcome = {
                "status": "partial" if number == "7" else "passed",
                "evidence": check(ctx),
            }
        except Exception as error:  # A failed check is a result too, so record it and go on.
            outcome = {"status": "failed", "error": scrub(f"{type(error).__name__}: {error}")[:800]}
        outcome["ran_at"] = started.strftime("%Y-%m-%d %H:%M UTC")
        outcome["seconds"] = round((datetime.now(UTC) - started).total_seconds())
        outcome["code"] = code_version()
        saved["checks"][number] = outcome
        RESULTS.write_text(json.dumps(saved, indent=2) + "\n")
        print(f"check {number}: {outcome['status']} in {outcome['seconds']} s")
        if "error" in outcome:
            print(f"  {outcome['error']}")

    write_report(saved, REPO / "docs" / "platform-check.md")
    failed = [
        n for n in CHECKS if saved["checks"].get(n, {}).get("status") not in ("passed", "partial")
    ]
    print(
        f"not passed yet: {failed}"
        if failed
        else "nothing failed; check 7 stays partial until Power BI is tested"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
