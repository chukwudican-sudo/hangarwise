"""Landing files for a fleet of any size, for the benchmarks only.

Every engine is a copy of one of NASA's train engines with a little noise, and flies 100 times in 50
days. A few readings get a problem, because finding those is part of the work that is measured.

This is a synthetic augmentation of C-MAPSS, like the simulated fleet itself. Only train engines are
used, so nothing here touches the engines that the backtest keeps apart.
"""

import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

from simulator.landing import to_json_lines
from simulator.readings import READING_COLUMNS
from simulator.source import SENSORS

# Even the shortest NASA engine lives longer than this, so every copy has the same length.
FLIGHTS = 100
FLIGHTS_PER_DAY = 2
START = pd.Timestamp("2026-01-01 06:00")
# Share of the readings that get each problem.
COPIED, CONFLICTING, EMPTY = 0.01, 0.005, 0.005
# Share of the engines with one sensor that gets stuck for the last 15 flights.
STUCK = 0.01
# Engines made at a time, so that a big fleet never has to fit in memory here.
BLOCK = 2_500


def _block(source: dict, engines: np.ndarray, rng: np.random.Generator) -> pd.DataFrame:
    """The readings of some engines, without problems. source: one entry per NASA engine."""
    chosen = engines % len(source["model"])
    rows = len(engines) * FLIGHTS
    sensors = source["sensors"][chosen].reshape(rows, len(SENSORS))
    # A thousandth of the value is about as much as two healthy engines differ.
    varies = np.repeat(source["varies"][chosen], FLIGHTS, axis=0)
    noisy = sensors * (1 + rng.normal(0, 0.001, sensors.shape) * varies)
    number = np.repeat(engines, FLIGHTS)
    cycle = np.tile(np.arange(1, FLIGHTS + 1), len(engines))
    hours = (cycle - 1) // FLIGHTS_PER_DAY * 24 + (cycle - 1) % FLIGHTS_PER_DAY * 8
    # Every engine has its own minute, or all flights in the fleet would land at once.
    landed = START + pd.to_timedelta(hours * 60 + number % 420, unit="min")
    names = pd.Series(number).map("{:06d}".format)
    table = pd.DataFrame(
        {
            "aircraft_id": "AC-" + names,
            "engine_serial": "ES-" + names,
            "engine_lifecycle_id": "AC-" + names + "-L01",
            "cycle": cycle,
            "event_time": landed,
        }
    )
    settings = pd.DataFrame(
        source["settings"][chosen].reshape(rows, 3), columns=["setting_1", "setting_2", "setting_3"]
    )
    values = pd.DataFrame(noisy.round(4), columns=SENSORS)
    return pd.concat([table, settings, values], axis=1)[READING_COLUMNS]


def _add_problems(table: pd.DataFrame, lively: np.ndarray, rng: np.random.Generator) -> None:
    """Empty and stuck sensor values. lively: per engine, a sensor that never repeats for long."""
    empty = rng.random(len(table)) < EMPTY
    which = rng.integers(0, len(SENSORS), len(table))
    stuck = np.repeat(rng.random(len(table) // FLIGHTS) < STUCK, FLIGHTS)
    late = table["cycle"].to_numpy() > FLIGHTS - 15
    for number, sensor in enumerate(SENSORS):
        values = table[sensor].to_numpy().copy()
        mine = stuck & late & (np.repeat(lively, FLIGHTS) == number)
        values[mine] = np.repeat(values[FLIGHTS - 15 :: FLIGHTS], FLIGHTS)[mine]
        values[empty & (which == number)] = np.nan
        table[sensor] = values


def _copies(table: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    """Readings that are sent twice: most are the same, some have another value."""
    chance = rng.random(len(table))
    again = table[chance < COPIED + CONFLICTING].copy()
    other = chance[chance < COPIED + CONFLICTING] < CONFLICTING
    again.loc[other, "sensor_02"] = again.loc[other, "sensor_02"] + 1.0
    return again


def _source(train: pd.DataFrame, models: dict[str, str], lively: set[tuple[str, str]]) -> dict:
    """NASA's engines as arrays, cut to the same number of flights."""
    table = train[train["cycle"] <= FLIGHTS].sort_values(["subset", "unit", "cycle"])
    lives = table.groupby(["subset", "unit"]).size()
    if (lives != FLIGHTS).any():
        raise ValueError(f"Every source engine needs at least {FLIGHTS} flights")
    subsets = lives.index.get_level_values("subset")
    first_lively = {
        subset: next(i for i, s in enumerate(SENSORS) if (models[subset], s) in lively)
        for subset in set(subsets)
    }
    sensors = table[SENSORS].to_numpy(dtype=float).reshape(len(lives), FLIGHTS, len(SENSORS))
    return {
        "model": np.array([models[s] for s in subsets]),
        "lively": np.array([first_lively[s] for s in subsets]),
        "settings": table[["setting_1", "setting_2", "setting_3"]]
        .to_numpy(dtype=float)
        .reshape(len(lives), FLIGHTS, 3),
        "sensors": sensors,
        # A sensor that always shows the same number on an engine must keep doing that.
        "varies": (np.ptp(sensors, axis=1) > 0).astype(float),
    }


def make_fleet(
    folder: Path,
    train: pd.DataFrame,
    models: dict[str, str],
    lively: set[tuple[str, str]],
    engines: int,
    seed: int = 1,
) -> dict[str, int]:
    """Write one landing file per day, one file with everything sent twice, and the engine list.

    train: NASA's train engines. models: subset -> engine model. lively: (model, sensor) pairs that
    never repeat a value for long, from quality.limits.
    """
    if folder.exists():
        shutil.rmtree(folder)
    readings = folder / "readings"
    readings.mkdir(parents=True)
    rng = np.random.default_rng(seed)
    source = _source(train, models, lively)
    rows = again = 0
    for first in range(0, engines, BLOCK):
        numbers = np.arange(first, min(first + BLOCK, engines))
        table = _block(source, numbers, rng)
        _add_problems(table, source["lively"][numbers % len(source["model"])], rng)
        for day, part in table.groupby((table["cycle"] - 1) // FLIGHTS_PER_DAY):
            stamp = f"{START.normalize() + pd.Timedelta(days=int(day) + 1):%Y%m%dT%H%M}Z"
            with (readings / f"readings_{stamp}.json").open("ab") as file:
                file.write(to_json_lines(part))
        twice = _copies(table, rng)
        last = START.normalize() + pd.Timedelta(days=FLIGHTS // FLIGHTS_PER_DAY, hours=1)
        with (readings / f"readings_{last:%Y%m%dT%H%M}Z_b.json").open("ab") as file:
            file.write(to_json_lines(twice))
        rows, again = rows + len(table), again + len(twice)
    numbers = np.arange(engines)
    pd.DataFrame(
        {
            "engine_lifecycle_id": [f"AC-{n:06d}-L01" for n in numbers],
            "engine_model": source["model"][numbers % len(source["model"])],
        }
    ).to_parquet(folder / "engines.parquet", index=False)
    details = {
        "engines": engines,
        "readings": rows,
        "sent_twice": again,
        "bytes": sum(path.stat().st_size for path in readings.iterdir()),
    }
    (folder / "fleet.json").write_text(json.dumps(details) + "\n")
    return details
