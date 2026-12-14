"""Same seed, same luck. And nothing public gives the answers away."""

from dataclasses import replace

import pytest
from fake_engines import lives_of

from simulator.policies import fixed_interval, no_maintenance, simulate
from simulator.world import build_world


def test_same_seed_gives_the_same_world_and_another_seed_does_not(config, engines, world):
    again = build_world(config, seed=5, partition="backtest", lives=lives_of(engines))
    other = build_world(config, seed=6, partition="backtest", lives=lives_of(engines))
    assert again.fingerprint() == world.fingerprint()
    assert other.fingerprint() != world.fingerprint()


def test_running_a_policy_never_changes_the_world(world):
    before = world.fingerprint()
    for policy in (no_maintenance, fixed_interval(20), fixed_interval(40)):
        simulate(world, policy)
        assert world.fingerprint() == before


def test_changing_one_kind_of_luck_leaves_the_rest_alone(config, engines, world):
    """Each purpose has its own random stream, so more relocations can't change who fails when."""
    other = build_world(
        replace(config, relocation_share=1.0), seed=5, partition="backtest", lives=lives_of(engines)
    )
    assert len(other.relocations) > len(world.relocations)
    assert other.truth.equals(world.truth)
    assert other.flights.equals(world.flights)


def test_engines_only_come_from_the_given_partition(world, engines):
    allowed = set(engines[["subset", "unit"]].itertuples(index=False, name=None))
    used = set(world.truth[["subset", "unit"]].itertuples(index=False, name=None))
    assert used <= allowed


def test_engine_model_matches_the_subset_it_copies(world, config):
    model = world.aircraft.set_index("aircraft_id")["engine_model"]
    expected = world.truth["aircraft_id"].map(model).map(dict(config.engine_models))
    assert (world.truth["subset"] == expected).all()


def test_engines_start_worn_but_alive(world):
    first = world.truth[world.truth["install_number"] == 1]
    later = world.truth[world.truth["install_number"] > 1]
    assert (first["start_cycle"] < first["failure_cycle"]).all()
    assert (later["start_cycle"] == 0).all()


def test_history_has_one_past_landing_per_earlier_cycle(world):
    first = world.truth.loc[world.truth["install_number"] == 1, "start_cycle"].to_numpy()
    past = world.flights[world.flights["day"] < 0].groupby("aircraft").size()
    assert past.reindex(range(len(first)), fill_value=0).tolist() == first.tolist()


def test_landings_are_in_order_and_inside_opening_hours(world, config):
    times = world.flights.groupby("aircraft")["landing_time"]
    assert times.apply(lambda t: t.is_monotonic_increasing and t.is_unique).all()
    hours = world.flights["landing_time"].dt.hour
    assert hours.between(config.first_hour, config.last_hour).all()


def test_public_tables_do_not_name_the_source_engine(world):
    for table in (world.aircraft, world.flights, world.relocations, world.spares):
        assert not {"subset", "unit", "failure_cycle", "start_cycle"} & set(table.columns)


@pytest.mark.parametrize(
    "change", [{"days": 0}, {"batch_minutes": 7}, {"crews_per_base": 0}, {"starting_wear_max": 1.0}]
)
def test_impossible_settings_are_refused(config, change):
    with pytest.raises(ValueError, match="Bad simulation config"):
        replace(config, **change)
