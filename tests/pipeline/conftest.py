"""A small simulated fleet, and an empty set of tables for it to flow through."""

import itertools
from dataclasses import replace
from pathlib import Path

import pytest
from fleet_fixtures import *  # noqa: F403

from pipelines.layout import Layout
from simulator.config import load_config

FEEDS = ("readings", "history", "corrections", "asset_events", "maintenance_events")
_number = itertools.count(1)


@pytest.fixture(scope="session")
def make_layout(spark, tmp_path_factory):
    """Returns a function that makes an empty landing folder and empty bronze and silver schemas."""
    made = []

    def make() -> Layout:
        folder = tmp_path_factory.mktemp("lake")
        layout = Layout(
            None, f"t{next(_number)}_", str(folder / "landing"), str(folder / "checkpoints")
        )
        for feed in FEEDS:
            (folder / "landing" / feed).mkdir(parents=True)
        for layer in ("bronze", "silver"):
            spark.sql(f"CREATE SCHEMA {layout.schema(layer)}")
        made.append(layout)
        return layout

    yield make
    for layout in made:
        for layer in ("bronze", "silver"):
            spark.sql(f"DROP SCHEMA {layout.schema(layer)} CASCADE")


@pytest.fixture(scope="session")
def config():
    """A shorter period than the simulator's own tests use, because every day costs Spark time."""
    return replace(load_config(), days=14, aircraft_per_base=6, relocation_share=0.3)


@pytest.fixture
def layout(make_layout):
    return make_layout()


@pytest.fixture
def landing(layout):
    return Path(layout.landing)
