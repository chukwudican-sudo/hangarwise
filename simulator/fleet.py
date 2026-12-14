"""The maintenance model: run the fleet day by day.

Every simulated day happens in this order:
  1. Finished jobs: the aircraft leaves the hangar with its new engine, crews and slots are free
     again, and repaired engines come back from the shop as spares.
  2. Relocations planned for today.
  3. Failed aircraft that are waiting get the first pick of crews, hangar slots and spares.
  4. The policy's planned swaps start, as long as there is a crew, a slot and a spare for each.
  5. Every aircraft that isn't grounded flies. An engine that reaches its failure cycle fails.

A swap always puts a different engine on the aircraft, and that engine starts a new life at cycle 1.
The old engine's counter is never reset.
"""

import datetime as dt
from collections import deque
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from simulator.world import World, day_start, lifecycle_id

FLYING, WAITING, IN_HANGAR = "flying", "waiting_for_repair", "in_hangar"

# Jobs start and aircraft return to service at this hour, before the first flight of the day.
WORK_HOUR = dt.timedelta(hours=5)


@dataclass
class Aircraft:
    index: int
    aircraft_id: str
    base: str
    engine_serial: str
    install_number: int
    cycles: int
    failure_cycle: int
    status: str = FLYING
    moving_to: str | None = None

    @property
    def engine_lifecycle_id(self) -> str:
        return lifecycle_id(self.aircraft_id, self.install_number)


@dataclass
class Job:
    aircraft: int
    base: str
    reason: str
    start_day: int
    # The first day on which the aircraft can fly again.
    end_day: int
    new_serial: str


@dataclass
class Hangar:
    """What one base has. Spares are kept in order of when they become available."""

    crews: int
    slots: int
    spares: deque[str] = field(default_factory=deque)
    # (day it is back, engine serial)
    in_shop: list[tuple[int, str]] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)
    queue: deque[int] = field(default_factory=deque)

    def can_start(self) -> bool:
        busy = len(self.jobs)
        return busy < self.crews and busy < self.slots and bool(self.spares)


@dataclass(frozen=True)
class FleetView:
    """What a planner is allowed to know at the start of a day. It holds no failure points."""

    day: int
    date: dt.date
    # aircraft_id, base, engine_model, engine_lifecycle_id, cycles, status
    aircraft: pd.DataFrame
    # base, free_crews, free_slots, spares
    bases: pd.DataFrame
    # base, engine_serial, back_on_day
    in_shop: pd.DataFrame
    # aircraft_id, base, reason, start_day, end_day
    jobs: pd.DataFrame


@dataclass
class FleetResult:
    """Everything that happened. flown says which reading of which engine life was recorded when."""

    flown: pd.DataFrame
    asset_events: pd.DataFrame
    maintenance_events: pd.DataFrame
    daily: pd.DataFrame
    refused: pd.DataFrame


class FleetSimulator:
    """Steps through the days. Call view(), decide, then step(decisions), until finished."""

    def __init__(
        self,
        world: World,
        crews: int | None = None,
        shop_days: int | None = None,
        swap_days: int | None = None,
        repair_days: int | None = None,
    ):
        # These can be changed per run, for the what-if scenarios and the sensitivity analysis. The
        # world, and with it everyone's luck, stays the same.
        self.world = world
        config = world.config
        self.shop_days = config.shop_days if shop_days is None else shop_days
        self.swap_days = config.planned_swap_days if swap_days is None else swap_days
        self.repair_days = config.failure_repair_days if repair_days is None else repair_days
        self.day = 0

        failure = world.truth.pivot(
            index="aircraft_id", columns="install_number", values="failure_cycle"
        )
        self._failure_cycles = failure.loc[world.aircraft["aircraft_id"]].to_numpy()
        starts = world.truth.loc[world.truth["install_number"] == 1].set_index("aircraft_id")
        self.aircraft = [
            Aircraft(
                index=row.Index,
                aircraft_id=row.aircraft_id,
                base=row.base,
                engine_serial=row.engine_serial,
                install_number=1,
                cycles=int(starts.at[row.aircraft_id, "start_cycle"]),
                failure_cycle=int(self._failure_cycles[row.Index, 0]),
            )
            for row in world.aircraft.itertuples()
        ]
        self.by_id = {a.aircraft_id: a for a in self.aircraft}
        self.hangars = {
            base.code: Hangar(
                crews=config.crews_per_base if crews is None else crews,
                slots=config.hangar_slots_per_base,
                spares=deque(world.spares.loc[world.spares["base"] == base.code, "engine_serial"]),
            )
            for base in config.bases
        }
        self._install_time = self._first_install_times()
        simulated = world.flights[world.flights["day"] >= 0]
        self._flights: dict[int, pd.DataFrame] = dict(iter(simulated.groupby("day")))
        moves = world.relocations
        self._moves = {day: group for day, group in moves.groupby("day")} if len(moves) else {}
        self._flown: list[tuple] = []
        self._asset_events: list[dict] = []
        self._maintenance_events: list[dict] = []
        self._daily: list[dict] = []
        self._refused: list[dict] = []
        for aircraft in self.aircraft:
            self._record_asset(aircraft, "initial", self._install_time[aircraft.index])

    # --- What the outside sees ----------------------------------------------------------------

    @property
    def finished(self) -> bool:
        return self.day >= self.world.config.days

    def view(self) -> FleetView:
        """Public state at the start of today, after finished jobs have been cleared."""
        self._finish_jobs()
        model = self.world.aircraft["engine_model"]
        return FleetView(
            day=self.day,
            date=day_start(self.world.config, self.day).date(),
            aircraft=pd.DataFrame(
                [
                    (
                        a.aircraft_id,
                        a.base,
                        model[a.index],
                        a.engine_lifecycle_id,
                        a.cycles,
                        a.status,
                    )
                    for a in self.aircraft
                ],
                columns=[
                    "aircraft_id",
                    "base",
                    "engine_model",
                    "engine_lifecycle_id",
                    "cycles",
                    "status",
                ],
            ),
            bases=pd.DataFrame(
                [
                    (code, h.crews - len(h.jobs), h.slots - len(h.jobs), len(h.spares))
                    for code, h in self.hangars.items()
                ],
                columns=["base", "free_crews", "free_slots", "spares"],
            ),
            in_shop=pd.DataFrame(
                [
                    (code, serial, day)
                    for code, h in self.hangars.items()
                    for day, serial in h.in_shop
                ],
                columns=["base", "engine_serial", "back_on_day"],
            ),
            jobs=pd.DataFrame(
                [
                    (self.aircraft[j.aircraft].aircraft_id, code, j.reason, j.start_day, j.end_day)
                    for code, h in self.hangars.items()
                    for j in h.jobs
                ],
                columns=["aircraft_id", "base", "reason", "start_day", "end_day"],
            ),
        )

    def step(self, swaps: list[str]) -> None:
        """Run one day. swaps: aircraft to start a planned swap on, most important first."""
        if self.finished:
            raise RuntimeError("The simulation is over")
        self._finish_jobs()
        self._relocate()
        for code, hangar in self.hangars.items():
            while hangar.queue and hangar.can_start():
                self._start_job(code, self.aircraft[hangar.queue.popleft()], "failure")
        for aircraft_id in dict.fromkeys(swaps):
            self._try_planned_swap(aircraft_id)
        self._record_day()
        self._fly()
        self.day += 1

    def result(self) -> FleetResult:
        flown = pd.DataFrame(
            self._flown,
            columns=["aircraft", "install_number", "engine_serial", "cycle", "event_time"],
        )
        events = pd.DataFrame(self._maintenance_events, columns=MAINTENANCE_COLUMNS)
        assets = pd.DataFrame(self._asset_events, columns=ASSET_COLUMNS)
        for table, prefix in ((events, "MNT"), (assets, "AST")):
            table["event_id"] = [f"{prefix}-{n:06d}" for n in range(1, len(table) + 1)]
        return FleetResult(
            flown=flown,
            asset_events=assets,
            maintenance_events=events,
            daily=pd.DataFrame(self._daily),
            refused=pd.DataFrame(self._refused, columns=["day", "aircraft_id", "reason"]),
        )

    # --- One day, step by step ----------------------------------------------------------------

    def _now(self) -> dt.datetime:
        return day_start(self.world.config, self.day) + WORK_HOUR

    def _finish_jobs(self) -> None:
        for hangar in self.hangars.values():
            for job in [j for j in hangar.jobs if j.end_day <= self.day]:
                hangar.jobs.remove(job)
                aircraft = self.aircraft[job.aircraft]
                aircraft.install_number += 1
                aircraft.engine_serial = job.new_serial
                aircraft.cycles = 0
                aircraft.failure_cycle = int(
                    self._failure_cycles[aircraft.index, aircraft.install_number - 1]
                )
                aircraft.status = FLYING
                self._install_time[aircraft.index] = self._now()
                self._record_maintenance(aircraft, "swap_completed", job.reason, self._now())
                self._record_asset(aircraft, "engine_installed", self._now())
            back = sorted(item for item in hangar.in_shop if item[0] <= self.day)
            hangar.in_shop = [item for item in hangar.in_shop if item[0] > self.day]
            hangar.spares.extend(serial for _, serial in back)

    def _relocate(self) -> None:
        for move in self._moves.get(self.day, pd.DataFrame()).itertuples():
            self.aircraft[move.aircraft].moving_to = move.new_base
        for aircraft in self.aircraft:
            # A grounded aircraft can't move yet. It moves on the first day it can fly again.
            if aircraft.moving_to and aircraft.status == FLYING:
                aircraft.base, aircraft.moving_to = aircraft.moving_to, None
                self._record_asset(aircraft, "relocated", self._now())

    def _try_planned_swap(self, aircraft_id: str) -> None:
        aircraft = self.by_id[aircraft_id]
        hangar = self.hangars[aircraft.base]
        if aircraft.status != FLYING:
            reason = f"aircraft is {aircraft.status}"
        elif not hangar.can_start():
            reason = "no crew, hangar slot or spare"
        else:
            self._start_job(aircraft.base, aircraft, "planned")
            return
        # Never bend a limit to please the policy. Write down that it asked for the impossible.
        self._refused.append({"day": self.day, "aircraft_id": aircraft_id, "reason": reason})

    def _start_job(self, base: str, aircraft: Aircraft, reason: str) -> None:
        hangar = self.hangars[base]
        days = self.swap_days if reason == "planned" else self.repair_days
        self._record_maintenance(aircraft, "swap_started", reason, self._now())
        self._record_asset(aircraft, "engine_removed", self._now(), engine_installed=False)
        hangar.jobs.append(
            Job(aircraft.index, base, reason, self.day, self.day + days, hangar.spares.popleft())
        )
        hangar.in_shop.append((self.day + self.shop_days, aircraft.engine_serial))
        aircraft.status = IN_HANGAR

    def _fly(self) -> None:
        today = self._flights.get(self.day)
        if today is None:
            return
        for index, landing in zip(
            today["aircraft"].to_numpy(), today["landing_time"].astype("object"), strict=True
        ):
            aircraft = self.aircraft[index]
            if aircraft.status != FLYING:
                continue
            aircraft.cycles += 1
            self._flown.append(
                (index, aircraft.install_number, aircraft.engine_serial, aircraft.cycles, landing)
            )
            if aircraft.cycles >= aircraft.failure_cycle:
                aircraft.status = WAITING
                self.hangars[aircraft.base].queue.append(index)
                self._record_maintenance(aircraft, "failure", "failure", landing)

    # --- Writing things down ------------------------------------------------------------------

    def _first_install_times(self) -> list[dt.datetime]:
        """The engines on the aircraft on day 1 were installed just before their first flight."""
        past = self.world.flights[self.world.flights["day"] < 0]
        first = past.groupby("aircraft")["landing_time"].min()
        start = day_start(self.world.config, 0)
        return [
            (first[i].to_pydatetime().replace(hour=0, minute=0, second=0) if i in first else start)
            + WORK_HOUR
            for i in range(len(self.world.aircraft))
        ]

    def _record_asset(
        self, aircraft: Aircraft, change: str, when: dt.datetime, engine_installed: bool = True
    ) -> None:
        details = self.world.aircraft.iloc[aircraft.index]
        self._asset_events.append(
            {
                "event_time": when,
                "change": change,
                "aircraft_id": aircraft.aircraft_id,
                "tail_number": details["tail_number"],
                "operator": details["operator"],
                "engine_model": details["engine_model"],
                "base": aircraft.base,
                "engine_serial": aircraft.engine_serial if engine_installed else None,
                "engine_lifecycle_id": aircraft.engine_lifecycle_id if engine_installed else None,
                "engine_install_time": self._install_time[aircraft.index]
                if engine_installed
                else None,
            }
        )

    def _record_maintenance(
        self, aircraft: Aircraft, event_type: str, reason: str, when: dt.datetime
    ) -> None:
        self._maintenance_events.append(
            {
                "event_time": when,
                "event_type": event_type,
                "reason": reason,
                "aircraft_id": aircraft.aircraft_id,
                "base": aircraft.base,
                "engine_serial": aircraft.engine_serial,
                "engine_lifecycle_id": aircraft.engine_lifecycle_id,
                "cycles": aircraft.cycles,
            }
        )

    def _record_day(self) -> None:
        for code, hangar in self.hangars.items():
            here = [a for a in self.aircraft if a.base == code]
            self._daily.append(
                {
                    "day": self.day,
                    "base": code,
                    "aircraft": len(here),
                    "available": sum(a.status == FLYING for a in here),
                    "waiting": len(hangar.queue),
                    "jobs": len(hangar.jobs),
                    "spares": len(hangar.spares),
                    "in_shop": len(hangar.in_shop),
                }
            )


ASSET_COLUMNS = [
    "event_id",
    "event_time",
    "change",
    "aircraft_id",
    "tail_number",
    "operator",
    "engine_model",
    "base",
    "engine_serial",
    "engine_lifecycle_id",
    "engine_install_time",
]
MAINTENANCE_COLUMNS = [
    "event_id",
    "event_time",
    "event_type",
    "reason",
    "aircraft_id",
    "base",
    "engine_serial",
    "engine_lifecycle_id",
    "cycles",
]


def history(world: World) -> pd.DataFrame:
    """Flights from before day 1, in the same shape as FleetResult.flown."""
    past = world.flights[world.flights["day"] < 0].sort_values(["aircraft", "landing_time"])
    return pd.DataFrame(
        {
            "aircraft": past["aircraft"].to_numpy(),
            "install_number": np.ones(len(past), dtype=np.int64),
            "engine_serial": world.aircraft["engine_serial"].to_numpy()[past["aircraft"]],
            "cycle": past.groupby("aircraft").cumcount().to_numpy() + 1,
            "event_time": past["landing_time"].to_numpy(),
        }
    )
