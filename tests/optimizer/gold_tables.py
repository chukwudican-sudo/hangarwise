"""What the pipeline's gold tables would hold for a simulated fleet, on any evening."""

import numpy as np
import pandas as pd


def evening(config, day):
    return pd.Timestamp(config.start_date) + pd.Timedelta(days=day + 1)


def snapshot_of(world, result, day):
    """What decision_snapshot holds on this evening, from the raw events, like the pipeline does."""
    until = evening(world.config, day)
    assets = result.asset_events[pd.to_datetime(result.asset_events["event_time"]) < until]
    now = assets.groupby("aircraft_id").tail(1).dropna(subset="engine_lifecycle_id")
    events = result.maintenance_events
    failed = events[
        (events["event_type"] == "failure") & (pd.to_datetime(events["event_time"]) < until)
    ]
    flown = result.flown[pd.to_datetime(result.flown["event_time"]) < until]
    ids = world.aircraft["aircraft_id"].to_numpy()[flown["aircraft"]]
    life = [f"{a}-L{n:02d}" for a, n in zip(ids, flown["install_number"], strict=True)]
    cycles = flown.groupby(pd.Series(life, index=flown.index))["cycle"].max()
    first = world.truth.set_index("engine_lifecycle_id")["start_cycle"]
    lives = now["engine_lifecycle_id"]
    return pd.DataFrame(
        {
            "aircraft_id": now["aircraft_id"],
            "base": now["base"],
            "status": np.where(lives.isin(failed["engine_lifecycle_id"]), "failed", "flying"),
            "last_cycle": lives.map(cycles).fillna(lives.map(first)).astype(int),
        }
    ).reset_index(drop=True)


def events_until(world, result, day):
    events = result.maintenance_events
    return events[pd.to_datetime(events["event_time"]) < evening(world.config, day)]
