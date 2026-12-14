"""Load config/simulation.yaml into checked, read-only settings."""

import datetime as dt
import hashlib
import json
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import yaml

from simulator.source import REPO, SENSORS, SUBSETS

SIMULATION_FILE = REPO / "config" / "simulation.yaml"
SENSORS_FILE = REPO / "config" / "sensors.yaml"


@dataclass(frozen=True)
class Base:
    code: str
    city: str
    latitude: float
    longitude: float
    engine_model: str


@dataclass(frozen=True)
class SimulationConfig:
    start_date: dt.date
    days: int
    aircraft_per_base: int
    starting_wear_min: float
    starting_wear_max: float
    relocation_share: float
    flights_per_day_min: float
    flights_per_day_max: float
    first_hour: int
    last_hour: int
    planned_swap_days: int
    failure_repair_days: int
    shop_days: int
    crews_per_base: int
    hangar_slots_per_base: int
    spares_per_base: int
    offset_share: float
    noise_share: float
    batch_minutes: int
    # engine model -> NASA subset
    engine_models: tuple[tuple[str, str], ...]
    bases: tuple[Base, ...]
    operators: tuple[str, ...]

    def __post_init__(self) -> None:
        models = dict(self.engine_models)
        checks = {
            "days must be positive": self.days > 0,
            "starting wear must be between 0 and 1": 0
            <= self.starting_wear_min
            <= self.starting_wear_max
            < 1,
            "flights per day: min can't be above max": 0
            < self.flights_per_day_min
            <= self.flights_per_day_max,
            "landing hours must be inside one day": 0 <= self.first_hour < self.last_hour <= 23,
            "durations must be at least one day": min(
                self.planned_swap_days, self.failure_repair_days, self.shop_days
            )
            >= 1,
            "every base needs a crew and a hangar slot": min(
                self.crews_per_base, self.hangar_slots_per_base
            )
            >= 1,
            "batch_minutes must divide an hour or be whole hours": 60 % self.batch_minutes == 0
            or (self.batch_minutes % 60 == 0 and 1440 % self.batch_minutes == 0),
            "engine models must use known subsets": set(models.values()) <= set(SUBSETS),
            "bases must use known engine models": all(b.engine_model in models for b in self.bases),
        }
        failed = [message for message, ok in checks.items() if not ok]
        if failed:
            raise ValueError("Bad simulation config: " + "; ".join(failed))

    def subset_of(self, engine_model: str) -> str:
        return dict(self.engine_models)[engine_model]

    def fingerprint(self) -> str:
        """Short hash of every setting, so results can be traced to the exact assumptions."""
        text = json.dumps(asdict(self), sort_keys=True, default=str)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


def load_config(path: Path = SIMULATION_FILE) -> SimulationConfig:
    raw = yaml.safe_load(path.read_text())
    fleet, flights = raw["fleet"], raw["flights"]
    readings, maintenance = raw["readings"], raw["maintenance"]
    return SimulationConfig(
        start_date=raw["start_date"],
        days=raw["days"],
        aircraft_per_base=fleet["aircraft_per_base"],
        starting_wear_min=fleet["starting_wear"]["min"],
        starting_wear_max=fleet["starting_wear"]["max"],
        relocation_share=fleet["relocation_share"],
        flights_per_day_min=flights["per_day"]["min"],
        flights_per_day_max=flights["per_day"]["max"],
        first_hour=flights["first_hour"],
        last_hour=flights["last_hour"],
        offset_share=readings["offset_share"],
        noise_share=readings["noise_share"],
        batch_minutes=raw["landing"]["batch_minutes"],
        engine_models=tuple((name, m["subset"]) for name, m in raw["engine_models"].items()),
        bases=tuple(Base(code=code, **details) for code, details in raw["bases"].items()),
        operators=tuple(raw["operators"]),
        **maintenance,
    )


@dataclass(frozen=True)
class Sensor:
    symbol: str
    name: str
    unit: str
    decimals: int


def load_sensors(path: Path = SENSORS_FILE) -> dict[str, Sensor]:
    raw = yaml.safe_load(path.read_text())
    sensors = {
        key: Sensor(**{f.name: value[f.name] for f in fields(Sensor)}) for key, value in raw.items()
    }
    if list(sensors) != SENSORS:
        raise ValueError("config/sensors.yaml must list sensor_01 to sensor_21 in order")
    return sensors
