"""The split must be fixed, complete, and never let one engine into two groups."""

import pandas as pd
import pytest

from simulator.partitions import PARTITIONS_FILE, load_partitions, only, split
from simulator.source import SUBSETS


def engine_keys(table):
    return set(table[["subset", "unit"]].itertuples(index=False, name=None))


def test_every_engine_is_in_exactly_one_partition(engines):
    keys = engines[["subset", "unit"]].drop_duplicates()
    result = split(keys)
    assert not result.duplicated(["subset", "unit"]).any()
    assert engine_keys(result) == engine_keys(keys)


def test_every_partition_gets_engines_from_every_subset(engines):
    result = split(engines[["subset", "unit"]].drop_duplicates())
    counts = result.groupby(["partition", "subset"]).size().unstack()
    assert counts.notna().all().all()
    assert (counts.loc["train"] > counts.loc["backtest"]).all()


def test_split_does_not_depend_on_row_order(engines):
    keys = engines[["subset", "unit"]].drop_duplicates()
    shuffled = keys.sample(frac=1, random_state=1)
    pd.testing.assert_frame_equal(split(keys), split(shuffled))


def test_partitions_share_no_readings(engines):
    partitions = split(engines[["subset", "unit"]].drop_duplicates())
    groups = {name: only(engines, name, partitions) for name in ("train", "validation", "backtest")}
    assert sum(len(g) for g in groups.values()) == len(engines)
    assert not engine_keys(groups["train"]) & engine_keys(groups["backtest"])
    assert not engine_keys(groups["train"]) & engine_keys(groups["validation"])
    assert not engine_keys(groups["validation"]) & engine_keys(groups["backtest"])
    with pytest.raises(ValueError, match="No engines"):
        only(engines, "typo", partitions)


def test_committed_split_is_the_one_the_code_makes():
    """Guards config/partitions.csv against hand edits and against changes to the split code."""
    committed = load_partitions()
    assert PARTITIONS_FILE.exists()
    assert committed.groupby("subset").size().to_dict() == dict(
        zip(SUBSETS, (100, 260, 100, 249), strict=True)
    )
    pd.testing.assert_frame_equal(committed, split(committed[["subset", "unit"]]))
