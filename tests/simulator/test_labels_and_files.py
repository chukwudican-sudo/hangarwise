"""Labels stay apart from the truth, and the files hold exactly what the contracts promise."""

import datetime as dt
import json

import pandas as pd
import pytest

from simulator import labels
from simulator.fleet import ASSET_COLUMNS, MAINTENANCE_COLUMNS
from simulator.landing import fingerprint
from simulator.policies import fixed_interval
from simulator.readings import READING_COLUMNS
from simulator.run import run_simulation, write_simulation


@pytest.fixture(scope="module")
def folder(tmp_path_factory, inputs, simulation):
    path = tmp_path_factory.mktemp("sim") / "run"
    write_simulation(path, inputs, simulation, {"policy": "test"})
    return path


def observed(simulation):
    return labels.observed_failures(simulation.world, simulation.fleet.maintenance_events)


def test_training_labels_never_include_backtest_engines(inputs, config):
    table = labels.training_labels(config, inputs.engines, inputs.partitions)
    assert set(table["partition"]) == {"train", "validation"}
    members = inputs.partitions[inputs.partitions["partition"] == "backtest"]
    forbidden = {f"HIST-{r.subset}-{r.unit:03d}" for r in members.itertuples()}
    assert forbidden and not forbidden & set(table["engine_lifecycle_id"])
    readings = labels.training_readings(config, inputs.engines, inputs.partitions)
    assert not forbidden & set(readings["engine_lifecycle_id"])
    assert readings["event_time"].max() < pd.Timestamp(config.start_date)


def test_early_swaps_are_not_failure_labels(simulation):
    """Lock-review safeguard 1: a swap hides the real failure point, and the data says so."""
    table = observed(simulation)
    truth = simulation.world.truth.set_index("engine_lifecycle_id")["failure_cycle"]
    expected = table["engine_lifecycle_id"].map(truth)
    failed, swapped = table["failed"], table["right_censored"]
    assert failed.sum() > 0 and swapped.sum() > 0
    assert (failed != swapped).all()
    assert (table.loc[failed, "cycles"] == expected[failed]).all()
    assert (table.loc[swapped, "cycles"] < expected[swapped]).all()
    # The hidden failure point must not be in the table in any form.
    assert not {"failure_cycle", "true_rul", "unit", "subset"} & set(table.columns)


def test_nothing_is_known_before_it_happened(simulation, config):
    table = observed(simulation)
    for day in range(0, config.days + 1, 5):
        date = config.start_date + dt.timedelta(days=day)
        known = labels.known_by(table, date)
        assert (known["ended_at"] < pd.Timestamp(date)).all()
    assert labels.known_by(table, config.start_date).empty


def test_truth_covers_every_engine_life_that_flew(simulation):
    truth = labels.lifecycle_truth(simulation.world)
    assert truth["engine_lifecycle_id"].is_unique
    assert set(simulation.clean["engine_lifecycle_id"]) <= set(truth["engine_lifecycle_id"])


def rows_of(folder, pattern):
    for path in sorted(folder.glob(pattern)):
        for line in path.read_text().splitlines():
            yield json.loads(line)


@pytest.mark.parametrize(
    ("pattern", "columns"),
    [
        ("landing/readings/*/*.json", READING_COLUMNS),
        ("landing/history/*.json", READING_COLUMNS),
        ("landing/asset_events/*/*.json", ASSET_COLUMNS),
        ("landing/maintenance_events/*/*.json", MAINTENANCE_COLUMNS),
    ],
)
def test_files_hold_exactly_the_promised_columns(folder, pattern, columns):
    """This is also the test that no answer ever leaks into the landing files."""
    seen = {key for row in rows_of(folder, pattern) for key in row}
    assert seen - {"vibration_aux"} == set(columns)


def test_files_hold_every_delivered_reading(folder, simulation):
    assert sum(1 for _ in rows_of(folder, "landing/readings/*/*.json")) == len(
        simulation.delivery.rows
    )
    assert sum(1 for _ in rows_of(folder, "landing/history/*.json")) == len(simulation.history)


def test_history_continues_into_the_first_day(simulation):
    last = simulation.history.groupby("engine_lifecycle_id")["cycle"].max()
    first = simulation.clean.groupby("engine_lifecycle_id")["cycle"].min()
    both = last.to_frame("last").join(first.rename("first"), how="inner")
    assert len(both) > 10
    assert (both["first"] == both["last"] + 1).all()


def test_truth_and_labels_are_in_separate_folders(folder):
    names = {p.name for p in folder.iterdir()}
    assert names == {"landing", "labels", "eval_truth", "corrections", "manifest.json"}
    assert {p.stem for p in (folder / "eval_truth").iterdir()} == {
        "lifecycle_truth",
        "official_test_rul",
        "fault_log",
    }


def test_same_seed_gives_byte_identical_files(folder, tmp_path, inputs, config, many_faults):
    prints = {}
    for seed in (5, 6):
        again = run_simulation(inputs, config, seed, "backtest", fixed_interval(35), many_faults)
        write_simulation(tmp_path / str(seed), inputs, again, {"policy": "test"})
        prints[seed] = fingerprint(tmp_path / str(seed))
    original = json.loads((folder / "manifest.json").read_text())
    assert prints[5] == original["fingerprint"]
    assert prints[6] != original["fingerprint"]
    assert "Simulated" in original["label"]


def test_never_replaces_a_folder_it_did_not_make(tmp_path, inputs, simulation):
    (tmp_path / "my_photos.txt").write_text("important")
    with pytest.raises(RuntimeError, match="isn't a simulation folder"):
        write_simulation(tmp_path, inputs, simulation, {})
    assert (tmp_path / "my_photos.txt").exists()
