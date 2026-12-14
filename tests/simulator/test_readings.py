"""Synthetic readings must stay close to the NASA engine they copy, without being a copy."""

import numpy as np
import pandas as pd

from simulator.policies import fixed_interval, no_maintenance
from simulator.readings import READING_COLUMNS
from simulator.run import run_simulation
from simulator.source import SENSORS, SETTINGS, regime_of

KEYS = ["engine_lifecycle_id", "cycle"]


def with_source(simulation, inputs):
    """Put every synthetic reading next to the NASA reading it came from."""
    truth = simulation.world.truth[["engine_lifecycle_id", "subset", "unit"]]
    table = simulation.clean.merge(truth, on="engine_lifecycle_id", validate="many_to_one")
    return table.merge(
        inputs.engines, on=["subset", "unit", "cycle"], suffixes=("", "_source"), validate="m:1"
    )


def test_a_reading_is_the_same_under_every_policy(inputs, config):
    """Same luck, down to the sensor noise: only the decisions may differ between policies."""
    one = run_simulation(inputs, config, 5, "backtest", no_maintenance, {}).clean
    two = run_simulation(inputs, config, 5, "backtest", fixed_interval(20), {}).clean
    both = one.merge(two, on=KEYS, suffixes=("_one", "_two"))
    assert len(both) > 500
    for name in (*SETTINGS, *SENSORS):
        assert (both[f"{name}_one"] == both[f"{name}_two"]).all(), name


def test_columns_follow_the_contract(simulation):
    assert list(simulation.clean.columns) == READING_COLUMNS
    assert simulation.clean.notna().all().all()
    assert not simulation.clean.duplicated(KEYS).any()


def test_readings_stay_close_to_their_source(simulation, inputs):
    table = with_source(simulation, inputs)
    regime = regime_of(table["setting_1"])
    stats = inputs.stats.set_index(["subset", "regime", "sensor"])
    for sensor in SENSORS:
        keys = pd.MultiIndex.from_arrays([table["subset"], regime, [sensor] * len(table)])
        spread = stats.loc[keys, "within_sd"].to_numpy() + stats.loc[keys, "between_sd"].to_numpy()
        difference = (table[sensor] - table[f"{sensor}_source"]).abs().to_numpy()
        assert (difference <= 3 * spread + 1).all(), sensor


def test_no_reading_is_an_exact_copy_of_a_public_nasa_row(simulation, inputs):
    table = with_source(simulation, inputs)
    same = np.ones(len(table), dtype=bool)
    for name in (*SETTINGS, *SENSORS):
        same &= (table[name] == table[f"{name}_source"]).to_numpy()
    assert not same.any()


def test_sensors_that_never_change_still_never_change(simulation):
    assert simulation.clean["sensor_01"].nunique() == 1


def test_two_copies_of_one_engine_are_not_identical(simulation):
    truth = simulation.world.truth.set_index("engine_lifecycle_id")[["subset", "unit"]]
    table = simulation.clean.join(truth, on="engine_lifecycle_id")
    groups = table[table["cycle"] == 5].groupby(["subset", "unit"])["sensor_09"]
    several = groups.filter(lambda v: len(v) > 1)
    assert len(several) > 0
    assert (groups.nunique()[groups.size() > 1] > 1).all()


def test_wear_is_still_visible(simulation, inputs):
    """The model has to find wear in this data, so the noise must not bury it."""
    table = with_source(simulation, inputs)
    one_condition = table[table["subset"] == "FD001"]
    assert one_condition["sensor_21"].corr(one_condition["sensor_21_source"]) > 0.95


def test_flying_condition_does_not_change(simulation, inputs):
    table = with_source(simulation, inputs)
    assert (regime_of(table["setting_1"]) == regime_of(table["setting_1_source"])).all()
