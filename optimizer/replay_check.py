"""Does Databricks see the same fleet as the simulator? Checked for every evening of the replay.

  python -m optimizer.replay_check

The planning job works out from gold who flies, who waits, which crews are busy and which spares
come back. Comparing that with another run of the same code proves little: both could be wrong in
the same way, and once they were. So this compares it with the simulator, which knows what really
happened.

Then it checks every published plan against the limits, counted from the simulator's own state.
"""

import datetime as dt
import sys

import pandas as pd

from optimizer.costs import load_costs
from optimizer.scenario import Scenario
from optimizer.situation import Durations, capacity
from optimizer.tonight import tomorrow_morning
from pipelines.workspace import owner_client, read_env, run_sql
from simulator.config import load_config
from simulator.fleet import FLYING, FleetSimulator, FleetView
from simulator.partitions import only
from simulator.policies import fixed_interval
from simulator.run import DEFAULT_INTERVAL, load_inputs
from simulator.world import build_world

GOLD = "assetiq.dev_gold"
HORIZON = 30


def simulator_views(config) -> list[FleetView]:
    """The fleet on every morning of the replay: seed 1, backtest engines, a fixed interval."""
    inputs = load_inputs()
    engines = only(inputs.engines, "backtest", inputs.partitions)
    lives = engines.groupby(["subset", "unit"])["cycle"].max().rename("life").reset_index()
    fleet = FleetSimulator(build_world(config, 1, "backtest", lives))
    rule, views = fixed_interval(DEFAULT_INTERVAL), []
    while not fleet.finished:
        view = fleet.view()
        views.append(view)
        fleet.step(rule(view))
    return views


def differences(mine: FleetView, real: FleetView) -> list[str]:
    """What differs between the fleet as Databricks sees it and the simulator's own state."""
    found = []
    a = mine.aircraft.set_index("aircraft_id").sort_index()
    b = real.aircraft.set_index("aircraft_id").sort_index()
    if list(a.index) != list(b.index):
        return [f"{len(set(a.index) ^ set(b.index))} aircraft are missing or too many"]
    for name in ("status", "base"):
        if count := int((a[name] != b[name]).sum()):
            found.append(f"{name} of {count} aircraft")
    # Fewer flights than in reality is fine: some readings arrive late, and a frozen decision only
    # knows what had arrived. More flights would mean that it knew the future.
    flying = b["status"] == FLYING
    if count := int((a["cycles"] > b["cycles"])[flying].sum()):
        found.append(f"too many flights for {count} aircraft")
    for name in ("free_crews", "free_slots", "spares"):
        left, right = (v.bases.set_index("base")[name] for v in (mine, real))
        if count := int((left != right.loc[left.index]).sum()):
            found.append(f"{name} at {count} bases")
    return found


def broken_limits(view: FleetView, plans: pd.DataFrame, config) -> int:
    """Count limits that the published plans of one evening break, from the simulator's state."""
    broken, costs = 0, load_costs()
    durations = Durations.of(config)
    for base, rows in plans.groupby("base_key"):
        jobs, spares, ground = capacity(view, base, HORIZON, durations, costs)
        starts = [(dt.date.fromisoformat(day) - view.date).days for day in rows["start_date"]]
        for day in range(len(jobs)):
            running = sum(s <= day < s + durations.swap_days for s in starts)
            broken += running > min(jobs[day], ground[day])
        for day in range(HORIZON):
            back = sum(s + durations.shop_days <= day for s in starts)
            broken += sum(s <= day for s in starts) > spares[day] + back
    return broken


def main() -> int:
    client, config = owner_client(read_env()), load_config()
    warehouse = next(iter(client.warehouses.list())).id

    def query(statement: str, columns: list[str]) -> pd.DataFrame:
        return pd.DataFrame(run_sql(client, warehouse, statement), columns=columns)

    views = simulator_views(config)
    snapshots = query(
        "SELECT cast(snapshot_date AS STRING), aircraft_id, base, status, last_cycle"
        f" FROM {GOLD}.decision_snapshot",
        ["day", "aircraft_id", "base", "status", "last_cycle"],
    ).astype({"last_cycle": int})
    events = query(
        "SELECT cast(e.event_time AS STRING), e.event_type, e.reason, d.aircraft_id, e.base_key"
        f" FROM {GOLD}.fact_maintenance_event e JOIN {GOLD}.dim_engine d USING (engine_key)",
        ["event_time", "event_type", "reason", "aircraft_id", "base"],
    )
    events["event_time"] = pd.to_datetime(events["event_time"])
    usual = Scenario(config.crews_per_base, config.shop_days).key
    plans = query(
        "SELECT date_key, base_key, aircraft_id, cast(start_date AS STRING)"
        f" FROM {GOLD}.fact_maintenance_plan WHERE scenario_key = '{usual}'",
        ["date_key", "base_key", "aircraft_id", "start_date"],
    )

    wrong = checked = planned = broken = 0
    for number, real in enumerate(views[1:]):
        date = config.start_date + dt.timedelta(days=number)
        snapshot = snapshots[snapshots["day"] == str(date)]
        if snapshot.empty:
            print(f"{date}: not frozen yet")
            continue
        known = events[events["event_time"] < pd.Timestamp(date + dt.timedelta(days=1))]
        checked += 1
        if found := differences(tomorrow_morning(snapshot, known, config, date), real):
            wrong += 1
            print(f"{date}: {', '.join(found)}")
        tonight = plans[plans["date_key"] == f"{date:%Y%m%d}"]
        planned += not tonight.empty
        if count := broken_limits(real, tonight, config):
            broken += count
            print(f"{date}: the plan breaks {count} limits")
    print(f"{checked} evenings compared with the simulator, {wrong} differ")
    print(f"{planned} evenings with plans, {broken} limits broken")
    return 1 if wrong or broken else 0


if __name__ == "__main__":
    sys.exit(main())
