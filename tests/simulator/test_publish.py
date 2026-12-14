"""Sending day 10 to Databricks must not send anything that only happens on day 11."""

import datetime as dt
import json

import pandas as pd
import pytest

from simulator.publish import landing_files, tables_to_send
from simulator.run import write_simulation


@pytest.fixture(scope="module")
def folder(tmp_path_factory, inputs, simulation):
    path = tmp_path_factory.mktemp("publish") / "run"
    write_simulation(path, inputs, simulation, {})
    return path


@pytest.mark.parametrize("days", [1, 10, 25])
def test_no_file_holds_anything_from_a_later_day(folder, config, days):
    cutoff = pd.Timestamp(config.start_date + dt.timedelta(days=days), tz="UTC")
    files = landing_files(folder, config.start_date, days)
    assert files
    for path in files:
        times = [json.loads(line)["event_time"] for line in path.read_text().splitlines()]
        # Fails on any time that isn't written exactly as the contract says.
        arrived = pd.to_datetime(times, format="%Y-%m-%dT%H:%M:%SZ", utc=True)
        assert arrived.max() < cutoff, path.name


def test_sending_every_day_sends_every_file(folder, config):
    everything = set((folder / "landing").rglob("*.json"))
    # One extra day, because the last flights of the last day land at midnight.
    assert set(landing_files(folder, config.start_date, config.days + 1)) == everything


@pytest.mark.parametrize("days", [1, 10, 25])
def test_observed_failures_stop_at_the_date(folder, config, days):
    today = config.start_date + dt.timedelta(days=days)
    table = tables_to_send(folder, config.start_date, days)["labels", "observed_failures"]
    assert (table["known_date"] <= today).all()
    assert (table["ended_at"] < pd.Timestamp(today, tz="UTC")).all()


def test_truth_only_goes_to_the_truth_schema(folder, config):
    tables = tables_to_send(folder, config.start_date, 10)
    for (schema, name), table in tables.items():
        if schema != "eval_truth":
            assert not {"start_cycle", "true_rul", "fault_id", "unit"} & set(table.columns), name
    assert {name for schema, name in tables if schema == "eval_truth"} == {
        "lifecycle_truth",
        "official_test_rul",
        "fault_log",
    }
