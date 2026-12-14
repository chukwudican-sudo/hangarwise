"""Shared fixtures: a small made-up set of engines and a small fleet that uses them."""

import copy
from dataclasses import replace

import pandas as pd
import pytest
from fake_engines import lives_of, make_engines

from simulator.config import load_config
from simulator.faults import load_faults
from simulator.partitions import only, split
from simulator.policies import fixed_interval
from simulator.profile import sensor_runs, sensor_stats
from simulator.run import Inputs, run_simulation
from simulator.world import build_world


@pytest.fixture(scope="session")
def engines():
    return make_engines()


@pytest.fixture(scope="session")
def config():
    return replace(load_config(), days=40, aircraft_per_base=6, relocation_share=0.3)


@pytest.fixture(scope="session")
def world(config, engines):
    return build_world(config, seed=5, partition="backtest", lives=lives_of(engines))


@pytest.fixture(scope="session")
def inputs(engines):
    """The same inputs as a real run, learned from the made-up engines."""
    partitions = split(engines[["subset", "unit"]].drop_duplicates())
    train = only(engines, "train", partitions)
    return Inputs(
        engines=engines,
        partitions=partitions,
        stats=sensor_stats(train),
        runs=sensor_runs(train),
        official_test_rul=pd.DataFrame({"subset": ["FD001"], "unit": [1], "true_rul": [10]}),
    )


@pytest.fixture(scope="session")
def many_faults():
    """More problems than the real settings, so a small fleet still gets several of each."""
    settings = copy.deepcopy(load_faults())
    for options in settings.values():
        options["count"] *= 30 if options["count"] < 50 else 5
    return settings


@pytest.fixture(scope="session")
def simulation(inputs, config, many_faults):
    return run_simulation(inputs, config, 5, "backtest", fixed_interval(35), many_faults)
