"""Metrics checked by hand, and baselines on made-up engines where the answer is known."""

import math

import numpy as np
import pandas as pd
import pytest

from ml.baselines import HEALTH_SENSORS, AverageLife, HealthIndexLine
from ml.metrics import (
    coverage,
    nasa_score,
    pinball,
    report,
    report_by,
    rmse,
    share_below,
)


def test_rmse_by_hand():
    assert rmse([10, 20], [13, 16]) == pytest.approx(math.sqrt((9 + 16) / 2))


def test_nasa_score_by_hand_and_punishes_late_predictions_more():
    assert nasa_score([50], [50]) == 0
    assert nasa_score([50], [60]) == pytest.approx(math.e - 1)
    assert nasa_score([50], [37]) == pytest.approx(math.e - 1)
    assert nasa_score([50, 50], [70, 70]) > nasa_score([50, 50], [30, 30])


def test_pinball_by_hand():
    assert pinball([100], [90], 0.1) == pytest.approx(1.0)
    assert pinball([100], [110], 0.1) == pytest.approx(9.0)
    assert pinball([100], [110], 0.9) == pytest.approx(1.0)


def test_share_below_and_coverage_by_hand():
    true = np.array([5, 15, 25, 35])
    assert share_below(true, np.full(4, 15)) == 0.25
    assert coverage(true, np.full(4, 15), np.full(4, 25)) == 0.5


def test_report_splits_by_model_and_life_left():
    table = pd.DataFrame(
        {
            "engine_model": ["A", "A", "B", "B"],
            "rul": [10, 25, 26, 200],
            "point": [10, 25, 26, 180],
            "p10": [5, 20, 30, 150],
            "p50": [10, 25, 40, 180],
            "p90": [20, 30, 50, 220],
        }
    )
    rows = report_by(table).set_index(["split", "group"])
    assert rows.at[("all", "all"), "rows"] == 4
    assert rows.at[("engine_model", "B"), "rmse"] == pytest.approx(math.sqrt(200))
    assert rows.at[("life_left", "0-25"), "rows"] == 2
    assert rows.at[("life_left", "26-50"), "coverage"] == 0
    assert rows.at[("life_left", "over 150"), "rows"] == 1
    assert report(table)["share_below_p10"] == 0.25


@pytest.fixture(scope="module")
def worn():
    """Engines whose sensors drift in a straight line, so a line should predict them well."""
    rng = np.random.default_rng(3)
    parts = []
    for model, average in (("A", 100), ("B", 200)):
        for number in range(40):
            life = int(rng.normal(average, average / 10))
            cycle = np.arange(1, life + 1)
            part = pd.DataFrame({"cycle": cycle, "rul": life - cycle, "engine_model": model})
            part["engine_lifecycle_id"] = f"{model}-{number}"
            for sensor in HEALTH_SENSORS:
                part[sensor] = rng.normal(0, 1, life)
            part[HEALTH_SENSORS[0]] = -(life - cycle) / 10 + rng.normal(0, 0.5, life)
            parts.append(part)
    return pd.concat(parts, ignore_index=True)


def test_average_life_is_average_minus_flights_done(worn):
    model = AverageLife().fit(worn)
    assert model.average["A"] == pytest.approx(100, abs=5)
    early = worn[(worn["engine_model"] == "A") & (worn["cycle"] == 10)]
    assert (model.predict(early)["point"] == model.average["A"] - 10).all()


def test_the_line_beats_average_life_when_sensors_show_wear(worn):
    line, average = HealthIndexLine().fit(worn), AverageLife().fit(worn)
    true = worn["rul"]
    assert rmse(true, line.predict(worn)["point"]) < 0.6 * rmse(
        true, average.predict(worn)["point"]
    )


@pytest.mark.parametrize("kind", [AverageLife, HealthIndexLine])
def test_baselines_give_an_ordered_range_that_covers_about_80_percent(worn, kind):
    table = kind().fit(worn).predict(worn)
    assert (table["p10"] <= table["p50"]).all() and (table["p50"] <= table["p90"]).all()
    assert (table >= 0).all().all()
    assert coverage(worn["rul"], table["p10"], table["p90"]) == pytest.approx(0.8, abs=0.05)


def test_an_untrusted_sensor_does_not_break_the_line(worn):
    model = HealthIndexLine().fit(worn)
    broken = worn.head(50).copy()
    broken[HEALTH_SENSORS[3]] = np.nan
    assert model.predict(broken).notna().all().all()
