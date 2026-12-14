"""Turn "this engine flew its 57th cycle at 14:05" into sensor values.

Each simulated engine replays one NASA engine, cycle by cycle, with two small changes: a fixed
offset (no two engines are built exactly alike) and random noise (no sensor is perfect). Both are
scaled from how much healthy train engines differ, so nothing is learned from other partitions.

This makes the fleet a synthetic augmentation of C-MAPSS, and it is labelled that way everywhere.
"""

import numpy as np
import pandas as pd

from simulator.config import load_sensors
from simulator.source import SENSORS, SETTINGS, regime_of
from simulator.world import World, lifecycle_id, stream

# The flying condition gets a tiny bit of noise too, smaller than NASA's own. Without it, an exact
# copy of a setting would show which public NASA engine a reading came from.
SETTING_NOISE = np.array([0.002, 0.0003, 0.0])
SETTING_DECIMALS = [4, 4, 1]

READING_COLUMNS = [
    "aircraft_id",
    "engine_serial",
    "engine_lifecycle_id",
    "cycle",
    "event_time",
    *SETTINGS,
    *SENSORS,
]


class ReadingMaker:
    """Looks up and adjusts the NASA values for any set of flown cycles of one world."""

    def __init__(self, world: World, engines: pd.DataFrame, stats: pd.DataFrame):
        """engines: NASA records of the world's partition. stats: config/sensor_stats.csv."""
        self.world = world
        ordered = engines.sort_values(["subset", "unit", "cycle"], ignore_index=True)
        self._settings = ordered[SETTINGS].to_numpy()
        self._sensors = ordered[SENSORS].to_numpy(dtype=float)
        first_row = ordered.reset_index().groupby(["subset", "unit"])["index"].min()

        truth = world.truth
        keys = pd.MultiIndex.from_frame(truth[["subset", "unit"]])
        self._first_row = first_row.loc[keys].to_numpy()
        self._row_of_life = pd.Series(truth.index, index=truth["engine_lifecycle_id"])
        self._failure_cycle = truth["failure_cycle"].to_numpy()

        # Spread of every sensor for every source row, from the flying condition it was recorded in.
        regime = regime_of(ordered["setting_1"])
        wide = stats.pivot(index=["subset", "regime"], columns="sensor")
        condition = pd.MultiIndex.from_arrays([ordered["subset"], regime])
        self._within = wide["within_sd"][SENSORS].loc[condition].to_numpy()
        self._between = wide["between_sd"][SENSORS].loc[condition].to_numpy()

        self._decimals = [s.decimals for s in load_sensors().values()]

    def make(self, flown: pd.DataFrame) -> pd.DataFrame:
        """flown: aircraft (row number), install_number, engine_serial, cycle, event_time."""
        ids = self.world.aircraft["aircraft_id"].to_numpy()
        aircraft_id = ids[flown["aircraft"]]
        lives = [
            lifecycle_id(a, n) for a, n in zip(aircraft_id, flown["install_number"], strict=True)
        ]
        life = self._row_of_life.loc[lives].to_numpy()
        cycle = flown["cycle"].to_numpy()
        source = self._first_row[life] + cycle - 1

        settings, sensors = self._settings[source].copy(), self._sensors[source].copy()

        # Group the rows by engine life, then adjust one life at a time.
        order = np.argsort(life, kind="stable")
        starts = np.flatnonzero(np.diff(life[order])) + 1
        for rows in np.split(order, starts):
            if len(rows):
                self._adjust(life[rows[0]], rows, cycle, source, settings, sensors)
        return self._table(flown, aircraft_id, lives, settings, sensors)

    def _adjust(self, life, rows, cycle, source, settings, sensors) -> None:
        """Add this engine's own offset and noise.

        The random numbers are drawn for the engine's whole life at once. So cycle 57 gets the same
        noise no matter which policy is running or which days are being produced.
        """
        config = self.world.config
        rng = stream(self.world.seed, "readings", int(life))
        offset = rng.standard_normal(len(SENSORS))
        noise = rng.standard_normal((self._failure_cycle[life], len(SENSORS)))
        jitter = rng.standard_normal((self._failure_cycle[life], len(SETTINGS)))
        at, src = cycle[rows] - 1, source[rows]
        sensors[rows] += config.offset_share * offset * self._between[src]
        sensors[rows] += config.noise_share * noise[at] * self._within[src]
        settings[rows] += jitter[at] * SETTING_NOISE

    def _table(self, flown, aircraft_id, lives, settings, sensors) -> pd.DataFrame:
        table = pd.DataFrame(
            {
                "aircraft_id": aircraft_id,
                "engine_serial": flown["engine_serial"].to_numpy(),
                "engine_lifecycle_id": lives,
                "cycle": flown["cycle"].to_numpy(),
                "event_time": pd.to_datetime(flown["event_time"].to_numpy()),
            }
        )
        # Adding 0.0 turns "-0.0" into "0.0", which would otherwise look like a different value.
        for i, name in enumerate(SETTINGS):
            table[name] = settings[:, i].round(SETTING_DECIMALS[i]) + 0.0
        values = {
            name: sensors[:, i].round(self._decimals[i]) + 0.0 for i, name in enumerate(SENSORS)
        }
        return pd.concat([table, pd.DataFrame(values)], axis=1)[READING_COLUMNS]
