"""Tuning, comparing and reporting: no peeking, no second try in silence, honest intervals."""

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from random_problems import COSTS

from optimizer import backtest, predictions, runs, sensitivity
from optimizer.backtest import VARIANTS, check_unchanged, words
from optimizer.compare import Difference, difference
from optimizer.measure import METRICS, by_day, measure
from optimizer.runs import Run, execute
from optimizer.settings import TITLES, load_settings, weights_for
from optimizer.situation import Durations
from optimizer.tune import best, optimizer_candidates, rank, simple_candidates
from simulator.policies import fixed_interval, simulate

# --- Paired differences ---------------------------------------------------------------------------


def table(**columns):
    rows = [
        {"variant": name, "seed": seed, "cost": value}
        for name, values in columns.items()
        for seed, value in enumerate(values)
    ]
    return pd.DataFrame(rows)


def test_difference_by_hand():
    """Differences 1, 2 and 3: average 2, standard error 1/√3, and t is 4.303 with two degrees."""
    gap = difference(table(a=[11, 22, 33], b=[10, 20, 30]), "cost", "a", "b")
    assert gap.mean == 2 and gap.worlds == 3
    assert gap.high - gap.mean == pytest.approx(4.303 / np.sqrt(3), abs=0.001)
    assert gap.share == pytest.approx(2 / 20)


def test_pairing_removes_the_luck_of_the_fleet():
    """Fleets differ by thousands, the policies by about ten. Only a paired comparison sees it."""
    rng = np.random.default_rng(1)
    luck = rng.normal(50_000, 8_000, 20)
    data = table(a=luck - 10 + rng.normal(0, 2, 20), b=luck)
    gap = difference(data, "cost", "a", "b")
    assert gap.is_clear and gap.mean == pytest.approx(-10, abs=2)


def test_no_real_difference_is_called_not_clear():
    rng = np.random.default_rng(2)
    gap = difference(table(a=rng.normal(0, 1, 20), b=rng.normal(0, 1, 20)), "cost", "a", "b")
    assert not gap.is_clear and "not clear" in words(gap)


def test_interval_covers_the_truth_about_95_percent_of_the_time():
    rng, hits = np.random.default_rng(3), 0
    for _ in range(1000):
        gap = difference(table(a=rng.normal(5, 3, 12), b=np.zeros(12)), "cost", "a", "b")
        hits += gap.low <= 5 <= gap.high
    assert 930 <= hits <= 970


def test_different_worlds_cannot_be_compared():
    data = table(a=[1, 2, 3], b=[1, 2, 3])
    with pytest.raises(ValueError, match="same worlds"):
        difference(data[:-1], "cost", "a", "b")


def test_words_show_direction_interval_and_share():
    assert words(Difference(-500, -700, -300, 20, 2000)) == "-500 (-700 to -300), -25%"


# --- Tuning ---------------------------------------------------------------------------------------


def test_tuning_never_touches_the_backtest():
    for candidate in [*simple_candidates(), *optimizer_candidates()]:
        assert {run.partition for run in candidate.runs("validation", [401])} == {"validation"}
    from optimizer import tune

    assert not set(tune.SEEDS) & set(backtest.SEEDS)


def test_ranking_under_other_costs_needs_no_new_runs():
    data = pd.DataFrame(
        {
            "policy": "fixed_interval",
            "settings": ["{flights: 100}"] * 2 + ["{flights: 200}"] * 2,
            "swaps": [300, 310, 100, 110],
            "failures": [0, 0, 30, 34],
            "downtime": 0,
            "wasted_life": 0,
            "cost": -1.0,
        }
    )
    assert best(rank(data, COSTS)) == {"fixed_interval": {"flights": 200}}
    dear = replace(COSTS, failure_repair=2000)
    assert best(rank(data, dear)) == {"fixed_interval": {"flights": 100}}
    assert rank(data, COSTS)["cost"].tolist() == [10_500 + 32 * 500, 30_500]


def test_settings_on_file_belong_to_the_three_policies():
    assert set(load_settings()) == set(TITLES)


# --- The lock on the backtest ---------------------------------------------------------------------


def test_second_try_with_other_settings_needs_a_reason(tmp_path):
    results, first = tmp_path / "results.json", {"settings": "a", "costs": "b"}
    assert check_unchanged(results, first, None) == []
    results.write_text(json.dumps({"assumptions": first, "reruns": []}))
    assert check_unchanged(results, first, None) == []
    other = first | {"settings": "c"}
    with pytest.raises(PermissionError, match="settings"):
        check_unchanged(results, other, None)
    assert check_unchanged(results, other, "a bug in X") == ["settings: a bug in X"]


# --- Running --------------------------------------------------------------------------------------


@pytest.fixture
def prepared(world, config, monkeypatch, tmp_path):
    """A small world with predictions that are right on average."""
    truth = world.truth[world.truth["install_number"] <= 6]
    rows = [
        pd.DataFrame(
            {
                "engine_lifecycle_id": life.engine_lifecycle_id,
                "cycle": np.arange(1, life.failure_cycle + 1),
            }
        ).assign(p50=lambda t, f=life.failure_cycle: (f - t["cycle"]).astype(float))
        for life in truth.itertuples()
    ]
    made = pd.concat(rows).sort_values(["engine_lifecycle_id", "cycle"], ignore_index=True)
    made["point"] = made["p50"]
    made["p10"], made["p90"] = (made["p50"] - 6).clip(lower=0), made["p50"] + 6
    monkeypatch.setattr(predictions, "FOLDER", tmp_path)
    made.to_parquet(predictions.file_of(world))
    runs._frozen.cache_clear()
    monkeypatch.setattr(runs, "_world", lambda partition, seed: world)
    monkeypatch.setattr(runs, "load_config", lambda: config)
    yield
    runs._frozen.cache_clear()


@pytest.mark.parametrize(
    ("policy", "settings"),
    [
        ("fixed_interval", {"flights": 35}),
        ("threshold", {"estimate": "p10", "flights": 10}),
        ("optimizer", {"risk_weight": 1.0, "waste_weight": 1.0, "effort": 0.3}),
    ],
)
def test_one_run_gives_all_metrics(prepared, policy, settings):
    run = Run("backtest", 5, policy, settings, costs=COSTS, label={"variant": "X"}, days=True)
    row = execute(run)
    assert {"seed", "policy", "variant", "life_at_end", *METRICS} <= set(row)
    assert ("fallback_days" in row) == (policy == "optimizer")
    # The days for the dashboard add up to the same totals.
    days = row["days"]
    assert days["cost"].sum() == pytest.approx(row["cost"])
    assert days["failures"].sum() == row["failures"] and days["swaps"].sum() == row["swaps"]


def test_changed_assumptions_reach_the_simulator_and_the_planner(prepared):
    settings = {"risk_weight": 1.0, "waste_weight": 1.0, "effort": 0.3}
    usual = execute(Run("backtest", 5, "optimizer", settings, costs=COSTS))
    slow = execute(Run("backtest", 5, "optimizer", settings, costs=COSTS, changes={"swap_days": 8}))
    one = execute(Run("backtest", 5, "optimizer", settings, costs=COSTS, changes={"crews": 1}))
    assert slow["downtime"] > usual["downtime"]
    assert one["cost"] != usual["cost"]
    changes = {"swap_days": 8, "repair_days": 12, "shop_days": 15}
    policy = runs.make_policy(Run("backtest", 5, "optimizer", settings, changes=changes))
    assert policy.durations == Durations(**changes)
    # If the planner didn't know about the change, it would ask for what isn't there.
    assert slow["refused"] <= 1 and one["refused"] <= 1


def test_every_day_of_the_dashboard_table(world):
    result = simulate(world, fixed_interval(35))
    days, total = by_day(world, result, COSTS), measure(world, result, COSTS)
    assert len(days) == world.config.days * len(world.config.bases)
    assert not days.duplicated(["date_key", "base_key"]).any()
    assert days["cost"].sum() == pytest.approx(total["cost"])


# --- What is varied -------------------------------------------------------------------------------


def test_sensitivity_changes_every_cost_and_duration_both_ways():
    cases = sensitivity.cases()
    assert len(cases) == 1 + 2 * 7
    usual = cases[0]
    for case in cases[1:]:
        costs_changed = case.costs != usual.costs
        assert costs_changed != bool(case.changes)
        assert ("+50%" in case.title) != ("-50%" in case.title)
    assert {tuple(case.changes.items()) for case in cases if case.changes} == {
        (("swap_days", 2),),
        (("swap_days", 6),),
        (("repair_days", 5),),
        (("repair_days", 15),),
        (("shop_days", 5),),
        (("shop_days", 15),),
    }


def test_backtest_runs_both_model_variants():
    assert {retrain for policy, retrain in VARIANTS.values() if policy == "optimizer"} == {
        True,
        False,
    }
    assert len(backtest.SEEDS) >= 10


def test_every_scenario_has_its_own_weights():
    """The usual scenario must get the usual weights, or the dashboard shows another planner."""
    from optimizer.scenario import scenarios

    for scenario in scenarios():
        assert set(weights_for(scenario.key)) == {"risk_weight", "waste_weight"}
    assert weights_for("c3-s10") == load_settings()["optimizer"]
