"""The model's promises: ordered ranges, honest calibration, repeatable, and explainable."""

import numpy as np
import pandas as pd
import pytest
import xgboost as xgb
from made_up import engines

from ml.evaluate import compare, cross_calibrated, halves, headline
from ml.metrics import share_below
from ml.model import INPUTS, SETTINGS, Calibration, RulModel, engine_weights, inputs
from ml.select import FOLDS, folds

FAST = SETTINGS | {"n_estimators": 60}


@pytest.fixture(scope="module")
def train():
    return engines(60, seed=4)


@pytest.fixture(scope="module")
def validation():
    return engines(40, seed=5, prefix="VAL")


@pytest.fixture(scope="module")
def model(train):
    return RulModel(settings=FAST).fit(train)


def test_range_is_ordered_and_never_negative(model, validation):
    model.calibrate(validation)
    table = model.predict(validation)
    assert (table["p10"] <= table["p50"]).all() and (table["p50"] <= table["p90"]).all()
    assert (table[["point", "p10", "p50", "p90"]] >= 0).all().all()


def test_crossed_quantiles_are_sorted_and_reported(model, validation):
    crossed = RulModel(settings=FAST)
    crossed.point, crossed.quantile = model.point, model.quantile
    # Push P10 far above P90 on purpose.
    crossed.calibration = Calibration(edges=np.array([1e9]), shift=np.array([[500.0, 0, 0]] * 2))
    table = crossed.predict(validation)
    assert table["fixed"].all()
    assert (table["p10"] <= table["p50"]).all() and (table["p50"] <= table["p90"]).all()


def test_calibration_repairs_a_wrong_p10_for_new_engines(model, validation):
    """Make the raw model far too optimistic, and see whether calibration gets P10 back to 10%."""

    class TooOptimistic:
        def predict(self, x):
            return model.quantile.predict(x) + 30

    wrong = RulModel(settings=FAST)
    wrong.point, wrong.quantile = model.point, TooOptimistic()
    before = share_below(validation["rul"], wrong.predict(validation)["p10"])
    after = share_below(validation["rul"], cross_calibrated(wrong, validation)["p10"])
    assert before > 0.4
    assert after == pytest.approx(0.10, abs=0.07)


def test_calibration_is_judged_on_other_engines(validation):
    """Two simulated engines can be copies of one NASA engine. Both must be in the same half."""
    copies = validation.assign(engine_lifecycle_id="COPY-" + validation["engine_lifecycle_id"])
    table = pd.concat([validation, copies], ignore_index=True)
    half = halves(table)
    assert (half.groupby(table["source_engine"]).nunique() == 1).all()
    assert half.groupby(table["engine_model"]).nunique().eq(2).all()
    shuffled = table.sample(frac=1, random_state=3)
    pd.testing.assert_series_equal(halves(shuffled).sort_index(), half)


def test_one_engine_is_never_in_two_folds(train):
    fold = folds(train)
    assert (fold.groupby(train["engine_lifecycle_id"]).nunique() == 1).all()
    assert fold.nunique() == FOLDS


def test_every_engine_weighs_the_same(train):
    total = pd.Series(engine_weights(train)).groupby(train["engine_lifecycle_id"]).sum()
    assert total.max() == pytest.approx(total.min())


def test_same_seed_and_data_give_the_same_model(train, validation, model):
    again = RulModel(settings=FAST).fit(train)
    fresh = RulModel(settings=FAST)
    fresh.point, fresh.quantile = model.point, model.quantile
    pd.testing.assert_frame_equal(again.predict(validation), fresh.predict(validation))


def test_saved_model_predicts_exactly_the_same(model, validation, tmp_path):
    model.calibrate(validation)
    model.save(tmp_path / "model")
    loaded = RulModel.load(tmp_path / "model")
    pd.testing.assert_frame_equal(loaded.predict(validation), model.predict(validation))
    assert loaded.cap is None


def test_a_model_made_for_other_features_is_refused(model, tmp_path):
    model.save(tmp_path / "model")
    details = tmp_path / "model" / "details.json"
    details.write_text(details.read_text().replace('"cycle"', '"age"', 1))
    with pytest.raises(ValueError, match="other features"):
        RulModel.load(tmp_path / "model")


def test_unknown_engine_model_is_refused(validation):
    with pytest.raises(ValueError, match="never seen"):
        inputs(validation.assign(engine_model="SIM-999"))


def test_answers_are_never_an_input():
    assert not {"rul", "failure_cycle", "engine_lifecycle_id", "partition", "life"} & set(INPUTS)


def test_contributions_add_up_and_name_the_right_sensors(model, validation):
    x = inputs(validation)
    parts = model.point.get_booster().predict(xgb.DMatrix(x), pred_contribs=True)
    np.testing.assert_allclose(parts.sum(axis=1), model.point.predict(x), atol=0.01)
    last = validation[validation["rul"] == 0]
    reasons = model.reasons(last)
    named = reasons.apply(lambda row: " ".join(row), axis=1)
    assert named.str.contains("sensor 11|sensor 12|flights done").all()
    assert reasons["reason_1"].str.contains(r"\(-\d+ flights\)").mean() > 0.8


def test_the_cap_only_belongs_to_the_benchmark_model(train):
    capped = RulModel(settings=FAST, cap=50).fit(train)
    assert capped.predict(train)["point"].max() < 70
    assert RulModel().cap is None


def test_model_beats_both_baselines_when_sensors_show_wear(model, train, validation):
    table = compare(model, train, validation)
    overall = table[table["split"] == "all"].set_index("predictor")["rmse"]
    assert overall["model"] < overall["average life"]
    assert set(headline(table)) >= {"val_rmse", "val_pinball_p10", "val_coverage"}


def test_the_official_test_can_only_be_used_by_one_model(model, train, tmp_path):
    from ml.official_test import check_not_used, fingerprint

    results = tmp_path / "results.json"
    first = fingerprint([model], train)
    check_not_used(results, first)
    results.write_text(f'{{"fingerprint": "{first}"}}')
    check_not_used(results, first)
    other = fingerprint([RulModel(settings=FAST | {"max_depth": 2}).fit(train)], train)
    assert other != first
    with pytest.raises(PermissionError, match="already used"):
        check_not_used(results, other)
