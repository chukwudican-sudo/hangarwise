"""Shared fixtures: a small made-up set of engines and a small fleet that uses them."""

from dataclasses import replace

import pytest
from fake_engines import lives_of, make_engines

from simulator.config import load_config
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
