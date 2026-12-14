"""Prepare gold for the dashboards: views, the policy comparison and the quality score.

  python -m bi.publish

The views belong to the pipeline login, like everything else it makes in gold. The comparison was
worked out on this computer by optimizer/scenarios.py, because it needs the truth, and is sent over.
"""

import json
from pathlib import Path

import pandas as pd

from optimizer.scenarios import FOLDER as SCENARIOS
from pipelines.gold import SQL
from pipelines.workspace import CATALOG, identity_client, owner_client, read_env, run_sql
from quality.score import total
from simulator.publish import Target, send_table
from simulator.source import REPO

PREFIX = "dev_"
QUALITY = REPO / "docs" / "data-quality-results.json"


def fault_score(path: Path = QUALITY) -> pd.DataFrame:
    """How many injected problems were caught, and how many legitimate events were handled right."""
    runs = json.loads(path.read_text())["runs"].values()
    # Only the fleets with problems, like docs/data-quality-report.md.
    runs = [run["score"] for run in runs if not run["clean"]]
    rows = [
        (kind, name.replace("_", " ").capitalize(), good, count)
        for part, kind in (("caught", "Problem caught"), ("handled", "Normal event handled right"))
        for name, (good, count) in sorted(total(runs, part).items())
    ]
    return pd.DataFrame(rows, columns=["kind", "what", "good", "total"])


def create_views(client, warehouse_id: str, prefix: str = PREFIX) -> list[str]:
    names = []
    for path in sorted((SQL / "bi").glob("*.sql")):
        statement = path.read_text().replace("{gold}", f"{CATALOG}.{prefix}gold")
        run_sql(client, warehouse_id, statement)
        names.append(path.stem)
    return names


def main() -> None:
    env = read_env()
    owner = owner_client(env)
    warehouse = next(iter(owner.warehouses.list())).id
    target = Target(owner, warehouse, PREFIX)
    for name in ("fact_policy_result", "fact_policy_day"):
        send_table(target, "gold", name, pd.read_parquet(SCENARIOS / f"{name}.parquet"))
        print(f"sent {name}")
    send_table(target, "gold", "bi_fault_score", fault_score())
    print("sent bi_fault_score")
    for name in create_views(identity_client(env, "pipeline"), warehouse):
        print(f"created {name}")


if __name__ == "__main__":
    main()
