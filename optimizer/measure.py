"""What a policy achieved in one simulated world, judged against the truth.

This is the only module in the optimizer package that looks at failure points, and it runs after the
last simulated day. Nothing here ever reaches a policy.
"""

import pandas as pd

from optimizer.costs import Costs
from simulator.fleet import FleetResult
from simulator.world import World

METRICS = ["failures", "downtime", "wasted_life", "swaps", "availability", "cost"]


def measure(world: World, result: FleetResult, costs: Costs) -> dict[str, float]:
    """The metrics of docs/contracts/plans.md, for the whole fleet over the whole period."""
    events, daily = result.maintenance_events, result.daily
    fails_at = world.truth.set_index("engine_lifecycle_id")["failure_cycle"]
    failures = int((events["event_type"] == "failure").sum())
    planned = events[(events["event_type"] == "swap_started") & (events["reason"] == "planned")]
    wasted = int((planned["engine_lifecycle_id"].map(fails_at) - planned["cycles"]).sum())
    downtime = int((daily["aircraft"] - daily["available"]).sum())
    return {
        "failures": failures,
        "downtime": downtime,
        "wasted_life": wasted,
        "swaps": len(planned),
        "availability": 1 - downtime / int(daily["aircraft"].sum()),
        "cost": total_cost(len(planned), failures, downtime, wasted, costs),
        "life_at_end": _life_at_end(world, result),
        "refused": len(result.refused),
    }


def total_cost(swaps, failures, downtime, wasted_life, costs: Costs):
    """Works for single numbers and for whole columns."""
    return (
        swaps * costs.planned_swap
        + failures * costs.failure_repair
        + downtime * costs.downtime_per_day
        + wasted_life * costs.wasted_flight
    )


def _life_at_end(world: World, result: FleetResult) -> int:
    """Flights still left in the fleet's engines after the last day.

    A policy could look cheap by simply leaving worn engines for the next quarter. This shows it.
    A swap or repair that has begun is already paid for, so there the new engine counts, also if it
    hasn't flown yet.
    """
    events = result.maintenance_events
    paid = (events["event_type"] == "failure") | (
        (events["event_type"] == "swap_started") & (events["reason"] == "planned")
    )
    ids = world.aircraft["aircraft_id"]
    engine = 1 + events[paid].groupby("aircraft_id").size().reindex(ids, fill_value=0)
    keys = pd.MultiIndex.from_arrays([ids, engine])
    life = world.truth.set_index(["aircraft_id", "install_number"])
    flown = result.flown.groupby(["aircraft", "install_number"])["cycle"].max()
    flown.index = flown.index.set_levels(ids.loc[flown.index.levels[0]], level=0)
    used = flown.reindex(keys).fillna(life["start_cycle"].reindex(keys))
    return int((life["failure_cycle"].reindex(keys) - used).sum())


def by_day(world: World, result: FleetResult, costs: Costs) -> pd.DataFrame:
    """One policy's days and bases, see fact_policy_day in the contract."""
    events = result.maintenance_events
    start = pd.Timestamp(world.config.start_date)
    day = (pd.to_datetime(events["event_time"]).dt.normalize() - start).dt.days
    events = events.assign(day=day)
    failed = events[events["event_type"] == "failure"]
    planned = events[(events["event_type"] == "swap_started") & (events["reason"] == "planned")]
    fails_at = world.truth.set_index("engine_lifecycle_id")["failure_cycle"]
    wasted = planned["engine_lifecycle_id"].map(fails_at) - planned["cycles"]
    keys = ["day", "base"]
    counts = pd.DataFrame(
        {
            "failures": failed.groupby(keys).size(),
            "swaps": planned.groupby(keys).size(),
            "wasted": planned.assign(wasted=wasted).groupby(keys)["wasted"].sum(),
        }
    )
    table = result.daily.merge(counts.reset_index(), on=keys, how="left")
    table[["failures", "swaps", "wasted"]] = (
        table[["failures", "swaps", "wasted"]].fillna(0).astype(int)
    )
    grounded = table["aircraft"] - table["available"]
    table["cost"] = total_cost(table["swaps"], table["failures"], grounded, table["wasted"], costs)
    dates = start + pd.to_timedelta(table["day"], unit="D")
    table["date_key"] = dates.dt.strftime("%Y%m%d").astype(int)
    return table.rename(columns={"base": "base_key"})[
        [
            "date_key",
            "base_key",
            "aircraft",
            "available",
            "failures",
            "swaps",
            "jobs",
            "spares",
            "cost",
        ]
    ]
