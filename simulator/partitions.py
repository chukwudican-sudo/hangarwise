"""Decide, once, which engines may be used for what.

This runs before any synthetic copy is made. Copies always stay in their original's partition, so
a model can never be tested on a copy of an engine it was trained on.

  python -m simulator.partitions      write config/partitions.csv (refuses to change it later)
"""

import sys

import numpy as np
import pandas as pd

from simulator.source import REPO, download, load_train

PARTITIONS_FILE = REPO / "config" / "partitions.csv"
SHARES = {"train": 0.6, "validation": 0.2, "backtest": 0.2}
SEED = 20261214


def split(engines: pd.DataFrame, seed: int = SEED) -> pd.DataFrame:
    """Split engines at random inside each subset, so every partition gets all four kinds."""
    rng = np.random.default_rng(seed)
    parts = []
    for subset, group in engines.groupby("subset", sort=True):
        units = rng.permutation(np.sort(group["unit"].unique()))
        validation = round(len(units) * SHARES["validation"])
        backtest = round(len(units) * SHARES["backtest"])
        labels = ["validation"] * validation + ["backtest"] * backtest
        labels += ["train"] * (len(units) - len(labels))
        parts.append(pd.DataFrame({"subset": subset, "unit": units, "partition": labels}))
    return pd.concat(parts).sort_values(["subset", "unit"], ignore_index=True)


def load_partitions() -> pd.DataFrame:
    return pd.read_csv(PARTITIONS_FILE)


def only(table: pd.DataFrame, partition: str, partitions: pd.DataFrame) -> pd.DataFrame:
    """Keep only the rows of engines that belong to one partition."""
    members = partitions.loc[partitions["partition"] == partition, ["subset", "unit"]]
    if members.empty:
        raise ValueError(f"No engines in partition {partition!r}")
    return table.merge(members, on=["subset", "unit"], how="inner", validate="many_to_one")


def main() -> int:
    download()
    result = split(load_train()[["subset", "unit"]].drop_duplicates())
    if PARTITIONS_FILE.exists():
        # Changing the split after a model has seen the train engines would leak test engines into
        # training, so this file is only ever written once.
        same = load_partitions().equals(result)
        print("partitions unchanged" if same else "REFUSED: the split would change")
        return 0 if same else 1
    PARTITIONS_FILE.parent.mkdir(exist_ok=True)
    result.to_csv(PARTITIONS_FILE, index=False)
    print(result.groupby(["subset", "partition"]).size().unstack().to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
