"""The three datasets that say when engines fail, kept apart on purpose.

training_labels     NASA's train and validation engines. Free to learn from.
observed_failures   what has already happened in the simulated fleet, with the date it was known.
eval_truth          what will happen. Only the backtest and the final evaluation may read it.
"""

import datetime as dt

import pandas as pd

from simulator.config import SimulationConfig
from simulator.source import SENSORS, SETTINGS
from simulator.world import World

TRUTH_COLUMNS = [
    "engine_lifecycle_id",
    "aircraft_id",
    "install_number",
    "subset",
    "unit",
    "start_cycle",
    "failure_cycle",
]


def _training_engines(
    config: SimulationConfig, engines: pd.DataFrame, partitions: pd.DataFrame
) -> pd.DataFrame:
    """NASA's train and validation records, with the project's own IDs."""
    allowed = partitions[partitions["partition"].isin(["train", "validation"])]
    table = engines.merge(allowed, on=["subset", "unit"], how="inner", validate="many_to_one")
    number = table["unit"].astype(str).str.zfill(3)
    table["engine_lifecycle_id"] = "HIST-" + table["subset"] + "-" + number
    table["engine_model"] = table["subset"].map({s: m for m, s in config.engine_models})
    return table


def training_labels(
    config: SimulationConfig, engines: pd.DataFrame, partitions: pd.DataFrame
) -> pd.DataFrame:
    table = _training_engines(config, engines, partitions)
    keys = ["engine_lifecycle_id", "engine_model", "partition"]
    return table.groupby(keys)["cycle"].max().rename("failure_cycle").reset_index()


def training_readings(
    config: SimulationConfig, engines: pd.DataFrame, partitions: pd.DataFrame
) -> pd.DataFrame:
    """The sensor records behind the labels. Dates are made up and end before the simulation."""
    table = _training_engines(config, engines, partitions)
    life = table.groupby("engine_lifecycle_id")["cycle"].transform("max")
    last_flight = pd.Timestamp(config.start_date) - pd.Timedelta(hours=12)
    table["event_time"] = last_flight - pd.to_timedelta((life - table["cycle"]) * 12, unit="h")
    columns = ["engine_lifecycle_id", "engine_model", "partition", "cycle", "event_time"]
    return table[[*columns, *SETTINGS, *SENSORS]].sort_values(
        ["engine_lifecycle_id", "cycle"], ignore_index=True
    )


def observed_failures(world: World, maintenance_events: pd.DataFrame) -> pd.DataFrame:
    """Every engine life that has ended, and from which date a job may use that knowledge.

    An engine that was swapped early never showed when it would have failed. That makes it
    right-censored: useful to know about, but not a failure label.
    """
    events = maintenance_events
    failed = events["event_type"] == "failure"
    swapped = (events["event_type"] == "swap_started") & (events["reason"] == "planned")
    ended = events[failed | swapped]
    model = world.aircraft.set_index("aircraft_id")["engine_model"]
    table = pd.DataFrame(
        {
            "engine_lifecycle_id": ended["engine_lifecycle_id"],
            "aircraft_id": ended["aircraft_id"],
            "engine_model": ended["aircraft_id"].map(model),
            "ended_at": pd.to_datetime(ended["event_time"]),
            # The day's jobs run after the day is over, so it can be used from the next day on.
            "known_date": (
                pd.to_datetime(ended["event_time"]).dt.normalize() + pd.Timedelta(days=1)
            ).dt.date,
            "cycles": ended["cycles"],
            "failed": ended["event_type"] == "failure",
        }
    )
    table["right_censored"] = ~table["failed"]
    return table.sort_values(["ended_at", "engine_lifecycle_id"], ignore_index=True)


def known_by(observed: pd.DataFrame, date: dt.date) -> pd.DataFrame:
    """What weekly retraining may use on a given simulated date."""
    return observed[observed["known_date"] <= date]


def lifecycle_truth(world: World) -> pd.DataFrame:
    return world.truth[TRUTH_COLUMNS]
