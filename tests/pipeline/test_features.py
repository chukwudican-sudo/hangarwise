"""Features must be right, must only look back, and must never mix two engines."""

import numpy as np
import pandas as pd
import pytest

from pipelines.features import (
    FEATURE_SENSORS,
    FEATURES,
    LONG,
    SHORT,
    healthy_levels,
    make_features,
    regime_of,
)
from simulator.source import regime_of as simulator_regime_of

KEY = ["engine_lifecycle_id", "cycle"]
MODELS = {"FD001": "SIM-100", "FD002": "SIM-200", "FD003": "SIM-300", "FD004": "SIM-400"}


@pytest.fixture(scope="module")
def levels(inputs):
    stats = inputs.stats[inputs.stats["sensor"].isin(FEATURE_SENSORS)]
    return [
        (MODELS[r.subset], int(r.regime), r.sensor, float(r.mean), float(r.within_sd))
        for r in stats.itertuples()
    ]


@pytest.fixture(scope="module")
def readings(engines):
    """Three engines, two of them flying in all six conditions, with one flight missing."""
    chosen = engines[(engines["unit"] == 1) & engines["subset"].isin(["FD001", "FD002", "FD004"])]
    table = chosen.assign(
        engine_lifecycle_id=chosen["subset"] + "-L01", engine_model=chosen["subset"].map(MODELS)
    )
    gap = (table["engine_lifecycle_id"] == "FD002-L01") & (table["cycle"] == 12)
    return table[~gap][[*KEY, "engine_model", "setting_1", *FEATURE_SENSORS]]


def run(spark, readings, levels, flags=None):
    if flags is not None:
        flags = spark.createDataFrame(flags, "engine_lifecycle_id STRING, cycle INT, sensor STRING")
    table = make_features(spark.createDataFrame(readings), flags, levels, [])
    return table.toPandas().sort_values(KEY, ignore_index=True)


def in_pandas(readings, levels):
    """The same features, written a second time in the simplest way: one flight at a time."""
    healthy = {(m, r, s): (mean, spread) for m, r, s, mean, spread in levels}
    rows = []
    for _, life in readings.groupby("engine_lifecycle_id"):
        life = life.sort_values("cycle").reset_index(drop=True)
        regime = simulator_regime_of(life["setting_1"])
        model = life["engine_model"].iloc[0]
        z = pd.DataFrame(
            {
                s: [
                    (value - healthy[model, r, s][0]) / healthy[model, r, s][1]
                    for value, r in zip(life[s], regime, strict=True)
                ]
                for s in FEATURE_SENSORS
            }
        )
        for i, cycle in enumerate(life["cycle"]):
            row = {"engine_lifecycle_id": life["engine_lifecycle_id"][i], "cycle": cycle}
            for s in FEATURE_SENSORS:
                near = (life["cycle"] <= cycle) & (life["cycle"] > cycle - SHORT)
                far = (life["cycle"] <= cycle) & (life["cycle"] > cycle - LONG)
                row[f"{s}_z"] = z[s][i]
                row[f"{s}_mean_{SHORT}"] = z[s][near].mean()
                row[f"{s}_mean_{LONG}"] = z[s][far].mean()
                row[f"{s}_sd_{LONG}"] = z[s][far].std()
                row[f"{s}_slope_{LONG}"] = (
                    np.polyfit(life["cycle"][far], z[s][far], 1)[0] if far.sum() > 1 else np.nan
                )
            rows.append(row)
    return pd.DataFrame(rows).sort_values(KEY, ignore_index=True)


def test_features_equal_a_simple_second_implementation(spark, readings, levels):
    spark_version, simple = run(spark, readings, levels), in_pandas(readings, levels)
    assert spark_version[KEY].astype(str).equals(simple[KEY].astype(str))
    for name in FEATURES:
        np.testing.assert_allclose(spark_version[name], simple[name], atol=1e-6, err_msg=name)


def test_changing_the_future_never_changes_an_earlier_feature(spark, readings, levels):
    """The leakage test. Rewrite every flight after cycle 15 and look at cycles 1 to 15."""
    changed = readings.copy()
    later = changed["cycle"] > 15
    changed.loc[later, FEATURE_SENSORS] = changed.loc[later, FEATURE_SENSORS] * 3 + 100
    before, after = run(spark, readings, levels), run(spark, changed, levels)
    early = before["cycle"] <= 15
    pd.testing.assert_frame_equal(before[early], after[early])
    assert not before[~early][FEATURES].equals(after[~early][FEATURES])


def test_deleting_the_future_never_changes_an_earlier_feature(spark, readings, levels):
    full = run(spark, readings, levels)
    cut = run(spark, readings[readings["cycle"] <= 15], levels)
    pd.testing.assert_frame_equal(full[full["cycle"] <= 15].reset_index(drop=True), cut)


def test_a_new_engine_inherits_nothing_from_the_old_one(spark, readings, levels):
    """Lock-review safeguard 4: the second engine on an aircraft starts with a clean history."""
    second = readings[readings["engine_lifecycle_id"] == "FD004-L01"].assign(
        engine_lifecycle_id="FD004-L02"
    )
    alone = run(spark, second, levels)
    worn = readings.copy()
    worn[FEATURE_SENSORS] = worn[FEATURE_SENSORS] + 500
    together = run(spark, pd.concat([worn, second]), levels)
    mine = together[together["engine_lifecycle_id"] == "FD004-L02"].reset_index(drop=True)
    pd.testing.assert_frame_equal(alone, mine)


def test_flagged_values_are_left_out_and_counted(spark, readings, levels):
    life, sensor = "FD001-L01", "sensor_09"
    flags = [(life, cycle, sensor) for cycle in (8, 9)] + [(life, 9, "sensor_01")]
    broken = readings.copy()
    bad = (broken["engine_lifecycle_id"] == life) & broken["cycle"].isin([8, 9])
    broken.loc[bad, sensor] = 1e9
    table = run(spark, broken, levels, flags).set_index(KEY)
    assert pd.isna(table.at[(life, 9), f"{sensor}_z"])
    assert table[f"{sensor}_mean_{LONG}"].abs().max() < 1e6
    # sensor_01 isn't a feature sensor, so leaving it out changes nothing and isn't counted.
    assert table.at[(life, 9), "masked_values"] == 2
    assert table.at[(life, 7), "masked_values"] == 0
    assert table.at[(life, 9 + LONG), "masked_values"] == 0


def test_first_flight_has_no_spread_and_no_trend(spark, readings, levels):
    first = run(spark, readings, levels).query("cycle == 1")
    assert first[f"sensor_09_sd_{LONG}"].isna().all()
    assert first[f"sensor_09_slope_{LONG}"].isna().all()
    assert first["sensor_09_z"].notna().all()


def test_wear_shows_up_in_the_features(spark, readings, levels):
    table = run(spark, readings, levels)
    for _, life in table.groupby("engine_lifecycle_id"):
        late, early = life.tail(5), life[life["cycle"].between(5, 12)]
        assert late["sensor_21_mean_5"].mean() > early["sensor_21_mean_5"].mean() + 3


def test_flying_condition_matches_the_simulator(spark, engines):
    sample = engines[["setting_1"]].drop_duplicates()
    table = spark.createDataFrame(sample).toDF("setting_1")
    found = table.select("setting_1", regime_of(table["setting_1"]).alias("regime")).toPandas()
    assert (found["regime"] == simulator_regime_of(found["setting_1"])).all()


def test_healthy_levels_come_from_the_train_statistics():
    rows = healthy_levels(MODELS)
    assert {row[2] for row in rows} == set(FEATURE_SENSORS)
    assert len(rows) == 14 * len(FEATURE_SENSORS)
    assert all(spread > 0 for *_, spread in rows)
