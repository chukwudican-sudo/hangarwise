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
        "cost": len(planned) * costs.planned_swap
        + failures * costs.failure_repair
        + downtime * costs.downtime_per_day
        + wasted * costs.wasted_flight,
        "life_at_end": _life_at_end(world, result),
        "refused": len(result.refused),
    }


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
