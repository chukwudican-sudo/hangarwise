"""Everything that is decided by luck, written down before day 1.

Why: to compare maintenance policies fairly, they must all face the same fleet, the same flights and
the same failure points. So all random choices are made here, once, from one seed. Afterwards the
only thing that differs between two runs is what the policy decides. (The textbook name for this is
"common random numbers".)

A World has two sides that never mix:
  public    the fleet, the flight plan, the relocations
  truth     which NASA engine every engine life copies, and when it fails
"""

import datetime as dt
import hashlib
import zlib
from dataclasses import dataclass

import numpy as np
import pandas as pd

from simulator.config import SimulationConfig


def stream(seed: int, *name: str | int) -> np.random.Generator:
    """An independent random stream for one purpose.

    Each purpose has its own stream, so changing one thing (say, adding a fault type) doesn't shift
    the random numbers of everything else.
    """
    return np.random.default_rng([seed, *(zlib.crc32(str(part).encode()) for part in name)])


@dataclass(frozen=True)
class World:
    config: SimulationConfig
    seed: int
    partition: str
    # One row per aircraft: aircraft_id, tail_number, operator, engine_model, base, engine_serial
    aircraft: pd.DataFrame
    # One row per planned landing: aircraft (row number), day, landing_time. Day 0 is the first
    # simulated day, and earlier days are history. An aircraft in the hangar misses its flights.
    flights: pd.DataFrame
    # One row per move: aircraft (row number), day, new_base
    relocations: pd.DataFrame
    # One row per spare on the shelf on day 1: base, engine_serial
    spares: pd.DataFrame
    # TRUTH. One row per prepared engine life. See eval_truth.lifecycle_truth in the contract.
    truth: pd.DataFrame

    def fingerprint(self) -> str:
        """Hash of every table. Two runs with equal fingerprints faced identical luck."""
        digest = hashlib.sha256(self.config.fingerprint().encode())
        for table in (self.aircraft, self.flights, self.relocations, self.spares, self.truth):
            digest.update(",".join(table.columns).encode())
            digest.update(pd.util.hash_pandas_object(table, index=False).to_numpy().tobytes())
        return digest.hexdigest()[:16]


def lifecycle_id(aircraft_id: str, install_number: int) -> str:
    """The same for every policy: the second engine on an aircraft is always ...-L02."""
    return f"{aircraft_id}-L{install_number:02d}"


def _make_aircraft(config: SimulationConfig, seed: int) -> pd.DataFrame:
    rng = stream(seed, "aircraft")
    rows = [
        (base.code, base.engine_model)
        for base in config.bases
        for _ in range(config.aircraft_per_base)
    ]
    count = len(rows)
    numbers = np.arange(1, count + 1)
    return pd.DataFrame(
        {
            "aircraft_id": [f"AC-{n:05d}" for n in numbers],
            "tail_number": [f"SIM-{n:05d}" for n in numbers],
            "operator": rng.choice(config.operators, size=count),
            "engine_model": [model for _, model in rows],
            "base": [code for code, _ in rows],
            "engine_serial": [f"ENG-{n:06d}" for n in numbers],
        }
    )


def _make_truth(
    config: SimulationConfig, seed: int, aircraft: pd.DataFrame, lives: pd.DataFrame
) -> pd.DataFrame:
    """Prepare, for every aircraft, the engine it starts with and all engines that may follow."""
    rng = stream(seed, "lives")
    # Even a policy that swaps as fast as possible can't use more engines than this.
    installs = config.days // (config.planned_swap_days + 1) + 2
    count = len(aircraft)
    subset = aircraft["engine_model"].map(dict(config.engine_models)).to_numpy()
    unit = np.zeros((count, installs), dtype=np.int64)
    failure = np.zeros((count, installs), dtype=np.int64)
    for name in np.unique(subset):
        pool = lives[lives["subset"] == name]
        if pool.empty:
            raise ValueError(f"No source engines for subset {name}")
        members = np.flatnonzero(subset == name)
        picks = rng.integers(0, len(pool), size=(len(members), installs))
        unit[members] = pool["unit"].to_numpy()[picks]
        failure[members] = pool["life"].to_numpy()[picks]
    wear = rng.uniform(config.starting_wear_min, config.starting_wear_max, size=count)
    start = np.zeros_like(unit)
    start[:, 0] = np.floor(wear * failure[:, 0]).astype(np.int64)

    numbers = np.tile(np.arange(1, installs + 1), count)
    owners = np.repeat(aircraft["aircraft_id"].to_numpy(), installs)
    return pd.DataFrame(
        {
            "engine_lifecycle_id": [
                lifecycle_id(a, n) for a, n in zip(owners, numbers, strict=True)
            ],
            "aircraft_id": owners,
            "install_number": numbers,
            "subset": np.repeat(subset, installs),
            "unit": unit.ravel(),
            "start_cycle": start.ravel(),
            "failure_cycle": failure.ravel(),
        }
    )


def _make_flights(config: SimulationConfig, seed: int, history_cycles: np.ndarray) -> pd.DataFrame:
    """Plan every landing: the simulated days, plus enough past days for each engine's history."""
    rng = stream(seed, "flights")
    count = len(history_cycles)
    rate = rng.uniform(config.flights_per_day_min, config.flights_per_day_max, size=count)
    # Every day has at least floor(min rate) flights, which bounds how far back history can go.
    fewest = max(int(np.floor(config.flights_per_day_min)), 1)
    past_days = int(np.ceil(history_cycles.max(initial=0) / fewest))
    days = np.arange(-past_days, config.days)

    whole, part = np.floor(rate).astype(int), rate - np.floor(rate)
    flights = whole[:, None] + (rng.random((count, len(days))) < part[:, None])
    flights = np.maximum(flights, 1)
    most = int(flights.max())

    # Spread a day's landings evenly over the day, then move each one by a random bit that is too
    # small to change their order.
    slot = np.arange(most)
    planned = slot[None, None, :] < flights[:, :, None]
    hours = config.last_hour - config.first_hour
    gap = hours / flights[:, :, None]
    jitter = rng.uniform(-0.45, 0.45, size=planned.shape)
    landing_hour = config.first_hour + (slot[None, None, :] + 0.5 + jitter) * gap

    aircraft_index, day_index, _ = np.nonzero(planned)
    seconds = np.round(landing_hour[planned] * 3600).astype("timedelta64[s]")
    start = np.datetime64(config.start_date, "s")
    day = days[day_index]
    table = pd.DataFrame(
        {
            "aircraft": aircraft_index,
            "day": day,
            "landing_time": start + day.astype("timedelta64[D]") + seconds,
        }
    )
    # Keep only as much history as each engine needs: its last start_cycle flights before day 0.
    past = table["day"] < 0
    back = table[past].groupby("aircraft").cumcount(ascending=False)
    too_old = back[back >= history_cycles[table.loc[past, "aircraft"]]].index
    return table.drop(index=too_old).reset_index(drop=True)


def _make_relocations(config: SimulationConfig, seed: int, aircraft: pd.DataFrame) -> pd.DataFrame:
    """Some aircraft move once to another base that flies the same engine model."""
    rng = stream(seed, "relocations")
    movers = np.flatnonzero(rng.random(len(aircraft)) < config.relocation_share)
    rows = []
    for index in movers:
        day = int(rng.integers(1, max(config.days, 2)))
        home, model = aircraft.loc[index, ["base", "engine_model"]]
        options = [b.code for b in config.bases if b.engine_model == model and b.code != home]
        if options and day < config.days:
            rows.append((int(index), day, str(rng.choice(options))))
    return pd.DataFrame(rows, columns=["aircraft", "day", "new_base"]).astype(
        {"aircraft": "int64", "day": "int64", "new_base": "object"}
    )


def build_world(config: SimulationConfig, seed: int, partition: str, lives: pd.DataFrame) -> World:
    """Make all random choices.

    lives: one row per NASA engine of this partition, with subset, unit and life (its last cycle).
    """
    lives = lives.sort_values(["subset", "unit"], ignore_index=True)
    aircraft = _make_aircraft(config, seed)
    truth = _make_truth(config, seed, aircraft, lives)
    first = truth.loc[truth["install_number"] == 1, "start_cycle"].to_numpy()
    spares = pd.DataFrame(
        [(base.code,) for base in config.bases for _ in range(config.spares_per_base)],
        columns=["base"],
    )
    spares["engine_serial"] = [f"ENG-{len(aircraft) + n:06d}" for n in range(1, len(spares) + 1)]
    return World(
        config=config,
        seed=seed,
        partition=partition,
        aircraft=aircraft,
        flights=_make_flights(config, seed, first),
        relocations=_make_relocations(config, seed, aircraft),
        spares=spares,
        truth=truth,
    )


def day_start(config: SimulationConfig, day: int) -> dt.datetime:
    return dt.datetime.combine(config.start_date, dt.time()) + dt.timedelta(days=day)
