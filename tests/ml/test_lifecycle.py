"""Retraining, promotion, scoring and drift: the rules that keep the model honest over time."""

import datetime as dt
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from made_up import engines
from mlflow.exceptions import MlflowException

from ml.drift import ALARM, drift_report, index
from ml.model import SETTINGS, RulModel
from ml.registry import Registry, judge
from ml.score import COLUMNS, health_band, score
from ml.train import with_fleet_failures

FAST = SETTINGS | {"n_estimators": 40}


@pytest.fixture(scope="module")
def labelled():
    train = engines(40, seed=4).assign(partition="train")
    validation = engines(20, seed=5, prefix="VAL").assign(partition="calibration")
    return pd.concat([train, validation], ignore_index=True)


@pytest.fixture(scope="module")
def model(labelled):
    train = labelled[labelled["partition"] == "train"]
    validation = labelled[labelled["partition"] == "calibration"]
    return RulModel(settings=FAST).fit(train).calibrate(validation)


# --- Retraining -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def fleet():
    return engines(4, seed=9, prefix="AC").drop(columns="rul")


def observed(fleet, *rows):
    """rows: (engine number, known date, did it really fail)"""
    life = fleet.groupby("engine_lifecycle_id")["cycle"].max()
    return pd.DataFrame(
        [
            {
                "engine_lifecycle_id": f"AC-{number:03d}",
                "known_date": dt.date.fromisoformat(date),
                "cycles": life[f"AC-{number:03d}"],
                "failed": failed,
                "right_censored": not failed,
            }
            for number, date, failed in rows
        ]
    )


def test_early_swaps_never_become_failures(labelled, fleet):
    table = observed(fleet, (0, "2026-01-10", True), (1, "2026-01-10", False))
    data = with_fleet_failures(labelled, fleet, table, "2026-01-31")
    used = set(data.train["engine_lifecycle_id"])
    assert "AC-000" in used and "AC-001" not in used
    assert data.fleet_engines == 1


def test_retraining_only_sees_what_was_known_by_then(labelled, fleet):
    table = observed(fleet, (0, "2026-01-10", True), (2, "2026-01-20", True))
    for date, expected in (("2026-01-09", 0), ("2026-01-10", 1), ("2026-01-20", 2)):
        assert with_fleet_failures(labelled, fleet, table, date).fleet_engines == expected


def test_fleet_engines_get_the_right_remaining_life(labelled, fleet):
    data = with_fleet_failures(
        labelled, fleet, observed(fleet, (0, "2026-01-10", True)), "2026-02-01"
    )
    mine = data.train[data.train["engine_lifecycle_id"] == "AC-000"]
    assert mine["rul"].min() == 0
    assert (mine["rul"] + mine["cycle"]).nunique() == 1


def test_validation_engines_never_reach_training(labelled, fleet):
    data = with_fleet_failures(
        labelled, fleet, observed(fleet, (0, "2026-01-10", True)), "2026-02-01"
    )
    assert not set(data.train["engine_lifecycle_id"]) & set(data.calibration["engine_lifecycle_id"])


# --- Champion and challenger ------------------------------------------------------------------

GOOD = {"val_pinball_p10": 5.0, "val_pinball_p10_close": 1.0, "val_share_below_p10": 0.10}


def test_first_model_becomes_champion():
    assert judge(GOOD, None).promote


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"val_pinball_p10": 5.1}, "isn't better"),
        ({"val_pinball_p10": 5.0}, "isn't better"),
        ({"val_pinball_p10": 4.0, "val_pinball_p10_close": 1.5}, "close to failure"),
        ({"val_pinball_p10": 4.0, "val_share_below_p10": 0.30}, "isn't a P10"),
        ({"val_pinball_p10": 4.0, "val_share_below_p10": 0.01}, "isn't a P10"),
    ],
)
def test_a_worse_challenger_is_never_promoted(change, reason):
    verdict = judge(GOOD | change, GOOD)
    assert not verdict.promote and reason in verdict.reason


def test_a_better_challenger_is_promoted():
    assert judge(GOOD | {"val_pinball_p10": 4.9}, GOOD).promote


def test_even_the_first_model_needs_an_honest_p10():
    assert not judge(GOOD | {"val_share_below_p10": 0.40}, None).promote


class FakeClient:
    """A registry that only remembers which version has which alias."""

    def __init__(self):
        self.aliases, self.tags = {}, {}

    def get_model_version_by_alias(self, name, alias):
        if alias not in self.aliases:
            raise MlflowException("no such alias", error_code=5)
        return SimpleNamespace(version=str(self.aliases[alias]))

    def set_registered_model_alias(self, name, alias, version):
        self.aliases[alias] = version

    def set_model_version_tag(self, name, version, key, value):
        self.tags[version] = value


def test_champion_only_changes_when_the_challenger_wins(labelled, model, monkeypatch):
    client = FakeClient()
    registry = Registry("assetiq.dev_ml.rul_model", client)
    monkeypatch.setattr(registry, "version_of", lambda alias: client.aliases.get(alias))
    train = labelled[labelled["partition"] == "train"]
    validation = labelled[labelled["partition"] == "calibration"].reset_index(drop=True)
    client.aliases["champion"] = 1
    monkeypatch.setattr(registry, "load", lambda version: model)
    # The same model again is not better than itself.
    verdict = registry.decide(2, model, train, validation)
    assert not verdict.promote
    assert client.aliases == {"champion": 1, "challenger": 2}
    assert client.tags["2"] == verdict.reason


# --- Scoring ----------------------------------------------------------------------------------


def snapshot():
    table = engines(6, seed=12, prefix="AC").groupby("engine_lifecycle_id").tail(1).copy()
    return (
        table.rename(columns={"cycle": "last_cycle"})
        .drop(columns="rul")
        .assign(
            snapshot_date=dt.date(2026, 1, 5),
            engine_key=lambda t: t["engine_lifecycle_id"] + "@202601010500",
            base="YYZ",
            status=["flying"] * 5 + ["failed"],
            flights_per_day=[2.0] * 4 + [np.nan, 2.0],
        )
    )


def test_every_flying_engine_gets_one_ordered_prediction(model):
    table = score(model, 3, snapshot())
    assert list(table.columns) == COLUMNS
    assert len(table) == 5 and table["engine_lifecycle_id"].is_unique
    assert (table["rul_p10"] <= table["rul_p50"]).all()
    assert (table["rul_p50"] <= table["rul_p90"]).all()
    assert (table["rul_p10"] >= 0).all()
    assert table.notna().all().all()
    assert (table["date_key"] == 20260105).all() and (table["model_version"] == 3).all()


def test_flights_become_days_with_the_aircrafts_own_rate(model):
    table = score(model, 3, snapshot())
    np.testing.assert_allclose(table["days_p10"], table["rul_p10"] / 2, atol=0.01)


def test_health_bands():
    days = pd.Series([0, 7, 7.1, 30, 31])
    assert list(health_band(days)) == ["act now", "act now", "watch", "watch", "healthy"]


# --- Drift ------------------------------------------------------------------------------------


def test_same_kind_of_data_shows_no_drift():
    table = drift_report(engines(150, seed=1), engines(150, seed=2))
    assert (table["verdict"] == "changed").sum() == 0


def test_a_moved_sensor_is_found():
    fleet = engines(80, seed=2)
    fleet["sensor_09_mean_20"] += 1.5
    table = drift_report(engines(150, seed=1), fleet)
    assert table["feature"][0] == "sensor_09_mean_20" and table["verdict"][0] == "changed"


def test_a_younger_fleet_is_not_mistaken_for_drift():
    """A fleet that swaps early has fewer worn engines. That's good maintenance, not drift."""
    fleet = engines(150, seed=2)
    young = fleet[fleet["cycle"] <= 60]
    training = engines(150, seed=1)
    # Sensor 11 rises with wear, so a plain comparison would raise a false alarm.
    worn = "sensor_11_mean_20"
    plain = index(training[worn].to_numpy(), np.ones(len(training)), young[worn].to_numpy())
    assert plain > ALARM
    table = drift_report(training, young).set_index("feature")
    assert table.at[worn, "verdict"] != "changed"


# --- The whole training step ------------------------------------------------------------------


def test_training_is_logged_completely_and_can_be_loaded_again(
    labelled, fleet, tmp_path, monkeypatch
):
    """The run must hold everything needed to make the model again."""
    import mlflow

    from ml import train as training
    from ml.registry import ARTIFACT

    monkeypatch.setattr("ml.model.SETTINGS", FAST)
    mlflow.set_tracking_uri(tmp_path.as_uri())
    mlflow.set_experiment("test")
    data = with_fleet_failures(
        labelled, fleet, observed(fleet, (0, "2026-01-10", True)), "2026-02-01"
    )
    made, version, run_id = training.train_and_log(data, {"labels_version": "7"}, None)
    assert version is None
    run = mlflow.get_run(run_id).data
    assert {"labels_version", "seed", "max_depth", "fleet_engines"} <= set(run.params)
    assert {"val_rmse", "val_pinball_p10", "val_share_below_p10"} <= set(run.metrics)
    folder = mlflow.artifacts.download_artifacts(run_id=run_id, artifact_path=ARTIFACT)
    loaded = mlflow.pyfunc.load_model(folder)
    sample = data.calibration.head(20)
    expected = made.predict(sample)[["point", "p10", "p50", "p90"]]
    np.testing.assert_allclose(loaded.predict(sample), expected)

    # The daily job loads the plain files, not MLflow's wrapper. That path once pointed to the wrong
    # folder, and only showed up on Databricks.
    registry = Registry("assetiq.dev_ml.rul_model", FakeClient())
    asked = []

    def download(artifact_uri, dst_path):
        asked.append(artifact_uri)
        return folder

    monkeypatch.setattr(mlflow.artifacts, "download_artifacts", download)
    plain = registry.load(3).predict(sample)[["point", "p10", "p50", "p90"]]
    np.testing.assert_allclose(plain, expected)
    assert asked == ["models:/assetiq.dev_ml.rul_model/3"]


def test_both_lists_of_ended_engines_agree(simulated_events):
    """The training job reads gold, the simulator its own events. Same rules, same answer."""
    from ml.jobs.train import observed_failures
    from simulator.labels import observed_failures as from_simulator

    world, events = simulated_events
    columns = ["engine_lifecycle_id", "known_date", "cycles", "failed", "right_censored"]
    ours = observed_failures(events)[columns].sort_values(columns[:1], ignore_index=True)
    theirs = from_simulator(world, events)[columns].sort_values(columns[:1], ignore_index=True)
    assert len(ours) > 20 and ours["failed"].any() and ours["right_censored"].any()
    pd.testing.assert_frame_equal(ours, theirs, check_dtype=False)


@pytest.fixture(scope="module")
def simulated_events():
    from dataclasses import replace

    from fake_engines import lives_of, make_engines

    from simulator.config import load_config
    from simulator.policies import fixed_interval, simulate
    from simulator.world import build_world

    config = replace(load_config(), days=40, aircraft_per_base=6)
    world = build_world(config, 5, "backtest", lives_of(make_engines()))
    return world, simulate(world, fixed_interval(35)).maintenance_events
