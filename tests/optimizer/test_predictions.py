"""Predictions are prepared before any policy runs. They must be the same ones the real pipeline
would have made, and retraining must only use what was known on the day."""

import numpy as np
import pandas as pd
import pytest
from made_up import engines as made_up_engines

from ml.model import RulModel
from optimizer.predictions import Frozen, Lookup, Retrained, all_flights, world_features, world_of
from pipelines.features import FEATURES, make_features
from pipelines.gold import load_reference
from simulator.fleet import FLYING, WAITING, FleetSimulator, history
from simulator.policies import fixed_interval, simulate
from simulator.readings import ReadingMaker

KEY = ["engine_lifecycle_id", "cycle"]


@pytest.fixture(scope="module")
def small_world(inputs, config):
    return world_of(inputs, config, "validation", 5)


@pytest.fixture(scope="module")
def prepared(spark, inputs, small_world):
    return world_features(spark, inputs, small_world, list(load_reference().levels))


# --- The prepared features ------------------------------------------------------------------------


def test_prepared_features_are_what_the_pipeline_would_have_made(
    spark, inputs, small_world, prepared
):
    """Fly a fleet under some policy, and make features from the flights that really happened."""
    engines = inputs.engines.merge(
        inputs.partitions.query("partition == 'validation'")[["subset", "unit"]]
    )
    maker = ReadingMaker(small_world, engines, inputs.stats)
    result = simulate(small_world, fixed_interval(35))
    flown = pd.concat([maker.make(history(small_world)), maker.make(result.flown)])
    model = small_world.aircraft.set_index("aircraft_id")["engine_model"]
    flown["engine_model"] = flown["aircraft_id"].map(model)
    table = spark.createDataFrame(flown.drop(columns=["event_time"]))
    real = make_features(table, None, list(load_reference().levels), []).toPandas()
    both = real.merge(prepared, on=KEY, suffixes=("", "_prepared"), how="left")
    assert len(both) == len(real) > 2000
    for name in FEATURES:
        np.testing.assert_allclose(both[name], both[f"{name}_prepared"], atol=1e-4)


def test_prepared_table_holds_no_answers(prepared, small_world):
    assert set(prepared.columns) == {*KEY, "engine_model", *FEATURES}
    nasa_names = set(small_world.truth["subset"])
    assert not prepared["engine_lifecycle_id"].str.contains("|".join(nasa_names)).any()


def test_every_flight_a_policy_could_see_is_there(small_world):
    flights = all_flights(small_world)
    result = simulate(small_world, fixed_interval(20))
    keys = ["aircraft", "install_number", "cycle"]
    assert len(result.flown.merge(flights, on=keys)) == len(result.flown)
    assert not flights.duplicated(keys).any()


def test_a_missing_prediction_is_an_error_and_never_a_guess():
    table = pd.DataFrame({"engine_lifecycle_id": ["A"] * 3 + ["B"] * 2, "cycle": [1, 2, 3, 1, 2]})
    lookup = Lookup(table)
    assert lookup.rows(pd.Series(["B", "A"]), pd.Series([2, 1])).tolist() == [4, 0]
    with pytest.raises(KeyError, match="No prediction"):
        lookup.rows(pd.Series(["C"]), pd.Series([1]))
    with pytest.raises(KeyError, match="No prediction"):
        lookup.rows(pd.Series(["B"]), pd.Series([3]))
    with pytest.raises(ValueError, match="sorted"):
        Lookup(table.iloc[::-1])


# --- Frozen and retrained -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def training():
    train = made_up_engines(40, seed=4).assign(partition="train")
    calibration = made_up_engines(20, seed=5, prefix="VAL").assign(partition="calibration")
    return pd.concat([train, calibration], ignore_index=True)


@pytest.fixture(scope="module")
def model(training):
    part = {name: rows for name, rows in training.groupby("partition")}
    return RulModel().fit(part["train"]).calibrate(part["calibration"])


def test_frozen_model_gives_the_prediction_for_this_engine_and_flight(small_world, prepared, model):
    predictions = model.predict(prepared)
    fleet = FleetSimulator(small_world)
    # Some swaps on the first day, so that a few engines are brand new when we look.
    for day in range(7):
        fleet.step(fleet.view().aircraft["aircraft_id"].tolist()[::5] if day == 0 else [])
    view = fleet.view()
    got = Frozen(prepared, predictions)(view)
    now = view.aircraft.set_index("aircraft_id")
    assert set(got.index) == set(now[(now["status"] == FLYING) & (now["cycles"] > 0)].index)
    assert now.loc[got.index, "cycles"].min() <= 5
    name = got.index[7]
    mine = (prepared["engine_lifecycle_id"] == now.at[name, "engine_lifecycle_id"]) & (
        prepared["cycle"] == now.at[name, "cycles"]
    )
    assert got.loc[name, "p10"] == predictions.loc[mine, "p10"].item()


def test_retraining_uses_only_failures_that_were_seen(small_world, prepared, model, training):
    """Compare with the simulator's own record of who failed before each retraining day."""
    forecaster = Retrained(prepared, training, model)
    fleet, seen = FleetSimulator(small_world), []
    while not fleet.finished:
        view = fleet.view()
        forecaster(view)
        seen.append(dict(forecaster.failures))
        fleet.step([])
    events = fleet.result().maintenance_events.query("event_type == 'failure'")
    start = pd.Timestamp(small_world.config.start_date)
    day = (pd.to_datetime(events["event_time"]).dt.normalize() - start).dt.days
    for today, known in enumerate(seen):
        before = events[day < today]
        real = dict(zip(before["engine_lifecycle_id"], before["cycles"], strict=True))
        assert known == real
    assert forecaster.log and all(entry["day"] % 7 == 0 for entry in forecaster.log)
    for entry in forecaster.log:
        assert entry["failures"] == len(seen[entry["day"]])
    # The same failures would give the same model, so it only trains when there is a new one.
    learned = [entry["failures"] for entry in forecaster.log]
    assert learned == sorted(set(learned))


def test_before_the_first_failure_retrained_equals_frozen(small_world, prepared, model, training):
    view = FleetSimulator(small_world).view()
    assert not (view.aircraft["status"] == WAITING).any()
    retrained = Retrained(prepared, training, model)(view)
    frozen = Frozen(prepared, model.predict(prepared))(view)
    pd.testing.assert_frame_equal(retrained[frozen.columns], frozen)


def test_a_worse_model_is_not_used(small_world, prepared, model, training, monkeypatch):
    forecaster = Retrained(prepared, training, model)
    worse = {**forecaster.score, "val_pinball_p10": forecaster.score["val_pinball_p10"] + 1}
    monkeypatch.setattr("optimizer.predictions.headline", lambda table: worse)
    fleet = FleetSimulator(small_world)
    while not fleet.finished:
        forecaster(fleet.view())
        fleet.step([])
    assert forecaster.log and not any(entry["promoted"] for entry in forecaster.log)
    assert forecaster.model is model
