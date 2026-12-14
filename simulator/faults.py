"""Damage some of the data on purpose, and write down exactly what was done.

Input: clean readings. Output: the rows as they will be delivered, the fault log, and corrected
files for the problems that stop the pipeline.

Rules:
  - No reading is part of two problems, so a missed problem can't hide behind another one.
  - Every problem type has its own random stream, separate from the fleet's luck.
  - Nothing in the delivered files, not even a file name, says which rows were damaged.
"""

from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import yaml

from simulator.config import load_sensors
from simulator.source import REPO, SENSORS
from simulator.world import World, stream

FAULTS_FILE = REPO / "config" / "faults.yaml"
LEGITIMATE = {"late_arrival", "out_of_order"}
RANKINE_TO_KELVIN = 5 / 9

# The counts in config/faults.yaml are meant for a run of this size.
STANDARD_RUN = 90 * 240

LOG_COLUMNS = [
    "fault_id",
    "fault_type",
    "kind",
    "engine_lifecycle_id",
    "cycle",
    "sensor",
    "file",
    "event_date",
]

# Largest first, while there is still room for a whole base or a whole day.
ORDER = [
    "unit_drift",
    "volume_anomaly",
    "schema_drift",
    "duplicate_file",
    "stuck_sensor",
    "sensor_dropout",
    "out_of_order",
    "conflicting_duplicate",
    "late_arrival",
]


def load_faults() -> dict[str, dict]:
    return yaml.safe_load(FAULTS_FILE.read_text())


def arrival_time(event_time: pd.Series, batch_minutes: int) -> pd.Series:
    """Readings are collected and land together at the end of each batch."""
    return event_time.dt.ceil(f"{batch_minutes}min")


def file_name(arrival: pd.Series, extra_number: pd.Series) -> pd.Series:
    """Where a reading lands. The name holds the arrival time, as promised in the contract.

    extra_number: 0 for the regular file of that hour, 1 for a second file, 2 for a third. The
    endings _b, _c and so on only mean "another file arrived this hour", never why.
    """
    day, minute = arrival.dt.strftime("%Y-%m-%d"), arrival.dt.strftime("%Y%m%dT%H%MZ")
    ending = extra_number.map(lambda n: "" if n == 0 else "_" + chr(ord("a") + n))
    return "readings/date=" + day + "/readings_" + minute + ending + ".json"


def base_at_flight(readings: pd.DataFrame, asset_events: pd.DataFrame) -> np.ndarray:
    """Where each aircraft was based when it flew, taking relocations into account."""
    # An aircraft can get an engine and move at the same moment. Sorting by event_id as well makes
    # sure the last of the two counts.
    ordered = asset_events.sort_values(["event_time", "event_id"])
    states = ordered[["aircraft_id", "event_time", "base"]]
    flights = readings[["aircraft_id", "event_time"]].reset_index().sort_values("event_time")
    joined = pd.merge_asof(flights, states, on="event_time", by="aircraft_id")
    return joined.sort_values("index")["base"].to_numpy()


@dataclass
class Delivery:
    # Reading columns plus "file", and possibly one unannounced column.
    rows: pd.DataFrame
    log: pd.DataFrame
    # fault_id -> the right values for every reading the problem touched
    corrections: dict[str, pd.DataFrame] = field(default_factory=dict)


class FaultInjector:
    """Applies the problems to one set of readings. Use it once."""

    def __init__(
        self,
        world: World,
        clean: pd.DataFrame,
        asset_events: pd.DataFrame,
        runs: pd.DataFrame,
        settings: dict[str, dict],
    ):
        """runs: config/sensor_runs.csv. settings: config/faults.yaml, or {} for a clean run."""
        config = world.config
        self.world, self.settings, self.runs = world, settings, runs
        self.clean = clean.reset_index(drop=True)
        self.batch = pd.Timedelta(minutes=config.batch_minutes)
        self.start = pd.Timestamp(config.start_date)
        self.end = self.start + pd.Timedelta(days=config.days)
        self.scale = config.days * len(world.aircraft) / STANDARD_RUN
        self.decimals = {name: sensor.decimals for name, sensor in load_sensors().items()}
        self.base = base_at_flight(self.clean, asset_events)
        self.model = self.clean["aircraft_id"].map(
            world.aircraft.set_index("aircraft_id")["engine_model"]
        )
        by_life = self.clean.sort_values(["engine_lifecycle_id", "cycle"])
        self.lives = [
            rows.to_numpy() for rows in by_life.groupby("engine_lifecycle_id").groups.values()
        ]

        self.rows = self.clean.copy()
        self.rows["arrival"] = arrival_time(self.clean["event_time"], config.batch_minutes)
        self.rows["copy"] = 0
        # Extra deliveries: copies of readings that arrive in a file of their own.
        self.copies: list[pd.DataFrame] = []
        self.used = np.zeros(len(clean), dtype=bool)
        self.lost = np.zeros(len(clean), dtype=bool)
        # Files whose content is already fixed. Nothing may be added to them afterwards.
        self.closed_files: set[pd.Timestamp] = set()
        self.log: list[pd.DataFrame] = []
        self.numbers: Counter[str] = Counter()
        self.corrections: dict[str, pd.DataFrame] = {}

    def run(self) -> Delivery:
        for fault_type in ORDER:
            if fault_type in self.settings:
                options = self.settings[fault_type]
                count = max(1, round(options["count"] * self.scale))
                rng = stream(self.world.seed, "fault", fault_type)
                getattr(self, f"_{fault_type}")(rng, count, options)
        return self._deliver()

    # --- Problems that touch a whole base, day or file ----------------------------------------

    def _unit_drift(self, rng, count, options) -> None:
        hot = [name for name, sensor in load_sensors().items() if sensor.unit == "rankine"]
        for rows in self._free_base_days(rng, count):
            self.rows.loc[rows, hot] = (self.rows.loc[rows, hot] * RANKINE_TO_KELVIN).round(2)
            fault_id = self._write(rows, "unit_drift")
            self.corrections[fault_id] = self.clean.loc[rows]

    def _volume_anomaly(self, rng, count, options) -> None:
        for rows in self._free_base_days(rng, count):
            size = max(1, round(len(rows) * options["missing_share"]))
            lost = np.sort(rng.choice(rows, size, replace=False))
            self.lost[lost] = True
            fault_id = self._write(lost, "volume_anomaly")
            self.corrections[fault_id] = self.clean.loc[lost]

    def _schema_drift(self, rng, count, options) -> None:
        date = self.rows["arrival"].dt.normalize()
        for day in self._free_groups(rng, count, date):
            rows = np.flatnonzero(date == day)
            self.rows.loc[rows, options["column"]] = rng.normal(1.0, 0.1, len(rows)).round(4)
            # Close the whole day, nights included: a late reading must not create a file without
            # the column.
            self.closed_files.update(
                pd.date_range(day, day + pd.Timedelta(days=1), freq=self.batch, inclusive="left")
            )
            self._write(rows, "schema_drift")

    def _duplicate_file(self, rng, count, options) -> None:
        arrival = self.rows["arrival"]
        in_time = arrival.where(arrival <= self._latest_start(options))
        for time in self._free_groups(rng, count, in_time):
            rows = np.flatnonzero(arrival == time)
            self.closed_files.add(time)
            self._write(rows, "duplicate_file", self._copy(rows, self._delay(rng, options)))

    # --- Problems with one sensor over several flights ----------------------------------------

    def _stuck_sensor(self, rng, count, options) -> None:
        for _ in range(count):
            # One more flight than the problem lasts: the one whose value gets repeated.
            rows = self._free_stretch(rng, self._length(rng, options) + 1)
            if rows is not None:
                sensor = str(rng.choice(self._lively(rows[0], options["healthy_run_below"])))
                self.rows.loc[rows[1:], sensor] = self.rows.at[rows[0], sensor]
                self.used[rows[0]] = True
                self._write(rows[1:], "stuck_sensor", sensor=sensor)

    def _sensor_dropout(self, rng, count, options) -> None:
        for _ in range(count):
            rows = self._free_stretch(rng, self._length(rng, options))
            if rows is not None:
                sensor = str(rng.choice(SENSORS))
                self.rows.loc[rows, sensor] = np.nan
                self._write(rows, "sensor_dropout", sensor=sensor)

    # --- Problems with single readings --------------------------------------------------------

    def _out_of_order(self, rng, count, options) -> None:
        for _ in range(count):
            rows = self._free_stretch(rng, 2)
            if rows is not None and self._move(
                rows[0], self.rows.at[rows[1], "arrival"] + self.batch
            ):
                self._write(rows, "out_of_order")

    def _conflicting_duplicate(self, rng, count, options) -> None:
        for row in self._free_readings(rng, count, options):
            copy = self._copy([row], self._delay(rng, options))
            for sensor in self._lively(row, below=15):
                change = 1 + rng.choice([-1, 1]) * options["change"]
                copy[sensor] = (copy[sensor] * change).round(self.decimals[sensor])
            self._write([row], "conflicting_duplicate", copy)

    def _late_arrival(self, rng, count, options) -> None:
        for row in self._free_readings(rng, count, options):
            if self._move(row, self.rows.at[row, "arrival"] + self._delay(rng, options)):
                self._write([row], "late_arrival")

    # --- Choosing where a problem goes --------------------------------------------------------

    def _free_groups(self, rng, count: int, key: pd.Series) -> list:
        """Pick whole groups of readings (a file, a day) that no other problem touches."""
        touched = pd.Series(self.used).groupby(key.to_numpy()).any()
        free = touched.index[~touched.to_numpy()]
        picks = rng.choice(len(free), min(count, len(free)), replace=False)
        return [free[i] for i in picks]

    def _free_base_days(self, rng, count: int) -> list[np.ndarray]:
        """Pick whole days of one base. Never in the first week: a check that compares a day with
        the days before it needs some normal days first."""
        day = self.clean["event_time"].dt.normalize()
        key = pd.Series(self.base) + day.dt.strftime(" %Y-%m-%d")
        key = key.where(day >= self.start + pd.Timedelta(days=7))
        chosen = self._free_groups(rng, count, key)
        rows = [np.flatnonzero(key == one) for one in chosen]
        for one in rows:
            self.used[one] = True
        return rows

    def _free_stretch(self, rng, length: int, attempts: int = 200) -> np.ndarray | None:
        """Pick consecutive flights of one engine life. None if there is no room left."""
        for _ in range(attempts):
            rows = self.lives[rng.integers(len(self.lives))]
            if len(rows) >= length:
                start = rng.integers(len(rows) - length + 1)
                chosen = rows[start : start + length]
                if not self.used[chosen].any():
                    return chosen
        return None

    def _free_readings(self, rng, count: int, options) -> np.ndarray:
        """Pick single readings that still arrive before the end, even with the longest delay."""
        in_time = (self.rows["arrival"] <= self._latest_start(options)).to_numpy()
        rows = np.flatnonzero(~self.used & in_time)
        return rng.choice(rows, min(count, len(rows)), replace=False)

    def _lively(self, row: int, below: int) -> list[str]:
        """Sensors that never repeat one value for long on a healthy engine of this model."""
        subset = self.world.config.subset_of(self.model[row])
        runs = self.runs[(self.runs["subset"] == subset) & (self.runs["longest_run"] < below)]
        return runs["sensor"].tolist()

    # --- Small steps --------------------------------------------------------------------------

    @staticmethod
    def _length(rng, options) -> int:
        return int(rng.integers(options["flights"]["min"], options["flights"]["max"] + 1))

    @staticmethod
    def _delay(rng, options) -> pd.Timedelta:
        hours = options["delay_hours"]
        return pd.Timedelta(hours=int(rng.integers(hours["min"], hours["max"] + 1)))

    def _latest_start(self, options) -> pd.Timestamp:
        # One spare day, because a delay is moved on when it would hit a closed file.
        return self.end - pd.Timedelta(hours=options["delay_hours"]["max"] + 24)

    def _move(self, row: int, arrival: pd.Timestamp) -> bool:
        """Let a reading arrive later. False if it would arrive after the simulation."""
        while arrival in self.closed_files:
            arrival += self.batch
        if arrival > self.end:
            return False
        self.rows.at[row, "arrival"] = arrival
        return True

    def _copy(self, rows, delay: pd.Timedelta) -> pd.DataFrame:
        copy = self.rows.loc[rows].copy()
        copy["arrival"] = copy["arrival"].max() + delay
        copy["copy"] = len(self.copies) + 1
        self.copies.append(copy)
        return copy

    def _write(self, rows, fault_type: str, copy: pd.DataFrame | None = None, sensor=None) -> str:
        """Add one problem to the log. The file is filled in later, when all arrivals are final."""
        self.numbers[fault_type] += 1
        fault_id = f"{fault_type}-{self.numbers[fault_type]:03d}"
        self.used[rows] = True
        chosen = self.clean.loc[rows]
        self.log.append(
            pd.DataFrame(
                {
                    "fault_id": fault_id,
                    "fault_type": fault_type,
                    "kind": "legitimate" if fault_type in LEGITIMATE else "corruption",
                    "engine_lifecycle_id": chosen["engine_lifecycle_id"].to_numpy(),
                    "cycle": chosen["cycle"].to_numpy(),
                    "sensor": sensor,
                    "event_date": chosen["event_time"].dt.date.to_numpy(),
                    "copy": 0 if copy is None else copy["copy"].iloc[0],
                }
            )
        )
        return fault_id

    def _deliver(self) -> Delivery:
        rows = pd.concat([self.rows[~self.lost], *self.copies], ignore_index=True)
        # Number the extra files of each hour: the second file is 1, the third is 2.
        extra = rows.loc[rows["copy"] > 0, ["arrival", "copy"]].drop_duplicates()
        extra = extra.sort_values(["arrival", "copy"])
        extra["number"] = extra.groupby("arrival").cumcount() + 1
        number = rows["copy"].map(extra.set_index("copy")["number"]).fillna(0).astype(int)
        rows["file"] = file_name(rows["arrival"], number)
        rows = rows.sort_values(["file", "event_time", "aircraft_id"], ignore_index=True)

        log = pd.DataFrame(columns=LOG_COLUMNS)
        if self.log:
            keys = ["engine_lifecycle_id", "cycle", "copy"]
            log = pd.concat(self.log, ignore_index=True).merge(
                rows[[*keys, "file"]], on=keys, how="left", validate="many_to_one"
            )[LOG_COLUMNS]
        return Delivery(rows.drop(columns=["arrival", "copy"]), log, self.corrections)
