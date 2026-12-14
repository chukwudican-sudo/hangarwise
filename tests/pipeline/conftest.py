"""A small simulated fleet, and an empty set of tables for it to flow through."""

import datetime as dt
import itertools
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from fleet_fixtures import *  # noqa: F403

from pipelines.bronze import load_bronze
from pipelines.daily import Period, update_silver
from pipelines.features import FEATURE_SENSORS
from pipelines.gold import Reference, load_reference
from pipelines.layout import Layout
from quality.checks import run_checks
from quality.limits import load_limits
from simulator.config import load_config
from simulator.faults import load_faults
from simulator.run import write_simulation

FEEDS = ("readings", "history", "corrections", "asset_events", "maintenance_events")
_number = itertools.count(1)


@pytest.fixture(scope="session")
def make_layout(spark, tmp_path_factory):
    """Returns a function that makes an empty landing folder and empty schemas."""
    made = []

    def make() -> Layout:
        folder = tmp_path_factory.mktemp("lake")
        layout = Layout(
            None, f"t{next(_number)}_", str(folder / "landing"), str(folder / "checkpoints")
        )
        for feed in FEEDS:
            (folder / "landing" / feed).mkdir(parents=True)
        for layer in ("bronze", "silver", "gold"):
            spark.sql(f"CREATE SCHEMA {layout.schema(layer)}")
        made.append(layout)
        return layout

    yield make
    for layout in made:
        for layer in ("bronze", "silver", "gold"):
            spark.sql(f"DROP SCHEMA {layout.schema(layer)} CASCADE")


@pytest.fixture(scope="session")
def config():
    """A shorter period than the simulator's own tests use, because every day costs Spark time."""
    return replace(load_config(), days=11, aircraft_per_base=6, relocation_share=0.3)


@pytest.fixture(scope="session")
def many_faults():
    """Several of every problem, squeezed into a short period."""
    settings = load_faults()
    special = {"schema_drift": 40, "unit_drift": 120, "volume_anomaly": 120}
    for name, options in settings.items():
        normal = options["count"] * (20 if options["count"] < 50 else 8)
        options["count"] = special.get(name, normal)
        if "delay_hours" in options:
            options["delay_hours"]["max"] = min(options["delay_hours"]["max"], 30)
    settings["stuck_sensor"]["flights"] = {"min": 15, "max": 17}
    return settings


@pytest.fixture
def layout(make_layout):
    return make_layout()


@pytest.fixture
def landing(layout):
    return Path(layout.landing)


@pytest.fixture(scope="session")
def limits(inputs):
    """The real limits, but with healthy values learned from the made-up train engines."""
    real = load_limits()
    models = {"FD001": "SIM-100", "FD002": "SIM-200", "FD003": "SIM-300", "FD004": "SIM-400"}
    hot = {sensor for _, _, sensor, _ in real.healthy_temperatures}
    stats = inputs.stats[inputs.stats["sensor"].isin(hot)]
    runs = inputs.runs[inputs.runs["longest_run"] < real.stuck_after_flights]
    return type(real)(
        **vars(real)
        | {
            "lively_sensors": tuple((models[r.subset], r.sensor) for r in runs.itertuples()),
            "healthy_temperatures": tuple(
                (models[r.subset], int(r.regime), r.sensor, float(r.mean))
                for r in stats.itertuples()
            ),
        }
    )


@pytest.fixture(scope="session")
def lake(spark, make_layout, tmp_path_factory, inputs, simulation, config, limits):
    """A simulated fleet with every kind of problem, processed day by day like in production.

    Loading it takes a while, so all tests share this one. They may rerun days, because that must
    not change anything, but they must not add data.
    """
    folder = tmp_path_factory.mktemp("sim") / "run"
    write_simulation(folder, inputs, simulation, {})
    layout = make_layout()
    shutil.copytree(folder / "landing", layout.landing, dirs_exist_ok=True)
    load_bronze(spark, layout, str(config.start_date))
    for number in range(config.days):
        day = str(config.start_date + dt.timedelta(days=number))
        update_silver(spark, layout, day)
        run_checks(spark, layout, day, limits)
    return layout


@pytest.fixture(scope="session")
def period(config):
    return Period(str(config.start_date), config.days)


@pytest.fixture(scope="session")
def reference(inputs):
    """The real bases, but healthy levels learned from the made-up train engines."""
    models = {"FD001": "SIM-100", "FD002": "SIM-200", "FD003": "SIM-300", "FD004": "SIM-400"}
    stats = inputs.stats[inputs.stats["sensor"].isin(FEATURE_SENSORS)]
    levels = tuple(
        (models[r.subset], int(r.regime), r.sensor, float(r.mean), float(r.within_sd))
        for r in stats.itertuples()
    )
    return Reference(bases=load_reference().bases, levels=levels)
