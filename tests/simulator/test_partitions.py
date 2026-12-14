"""The split must be fixed, complete, and never let one engine into two groups."""

import pandas as pd
import pytest

from simulator.partitions import PARTITIONS_FILE, load_partitions, only, split
from simulator.policies import fixed_interval
from simulator.profile import RUNS_FILE, STATS_FILE, sensor_runs, sensor_stats
from simulator.run import run_simulation
from simulator.source import SOURCE_DIR, SUBSETS, load_train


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


@pytest.mark.parametrize("partition", ["validation", "backtest"])
def test_the_fleet_only_flies_engines_from_its_own_partition(inputs, config, partition):
    """The most important test in the project. If the fleet copied engines that the model was
    trained on, every result after this point would be worthless."""
    simulation = run_simulation(inputs, config, 5, partition, fixed_interval(35), {})
    allowed = engine_keys(inputs.partitions[inputs.partitions["partition"] == partition])
    used = engine_keys(simulation.world.truth)
    assert used <= allowed
    others = engine_keys(inputs.partitions[inputs.partitions["partition"] != partition])
    assert not used & others


@pytest.mark.skipif(not (SOURCE_DIR / "SHA256").exists(), reason="needs NASA's data")
def test_committed_statistics_come_from_train_engines_only():
    """Runs on a computer that has the data. Rebuilds both files from train engines alone."""
    train = only(load_train(), "train", load_partitions())
    pd.testing.assert_frame_equal(pd.read_csv(STATS_FILE), sensor_stats(train))
    pd.testing.assert_frame_equal(pd.read_csv(RUNS_FILE), sensor_runs(train))
