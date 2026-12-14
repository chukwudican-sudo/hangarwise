"""Two simple maintenance policies, for testing the simulator and producing demo data.

A policy is a function: it gets a FleetView and returns the aircraft to start a swap on today, most
urgent first. It never gets the World, which holds the failure points.

The tuned baselines and the optimizer are built later, in the optimizer package.
"""

from collections.abc import Callable

from simulator.fleet import FLYING, FleetResult, FleetSimulator, FleetView
from simulator.world import World

Policy = Callable[[FleetView], list[str]]


def no_maintenance(view: FleetView) -> list[str]:
    """Fly every engine until it fails."""
    return []


def fixed_interval(cycles: int) -> Policy:
    """Swap every engine after the same number of flights, as far as crews and spares allow."""

    def decide(view: FleetView) -> list[str]:
        room = view.bases.set_index("base")[["free_crews", "free_slots", "spares"]].min(axis=1)
        due = view.aircraft[
            (view.aircraft["cycles"] >= cycles) & (view.aircraft["status"] == FLYING)
        ].sort_values(["cycles", "aircraft_id"], ascending=[False, True])
        # Failed aircraft waiting in line get crews first, so leave room for them.
        waiting = view.aircraft[view.aircraft["status"] == "waiting_for_repair"]
        room = room.sub(waiting.groupby("base").size(), fill_value=0).clip(lower=0)
        rank = due.groupby("base").cumcount()
        return due.loc[rank < due["base"].map(room), "aircraft_id"].tolist()

    return decide


def simulate(world: World, policy: Policy, **changes: int) -> FleetResult:
    """Run the whole simulated period under one policy.

    changes: crews, shop_days, swap_days or repair_days, where they differ from the settings.
    """
    fleet = FleetSimulator(world, **changes)
    while not fleet.finished:
        fleet.step(policy(fleet.view()))
    return fleet.result()
