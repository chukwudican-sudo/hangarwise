"""Delivering day by day must send every file once, on the right day, and never the answers."""

import datetime as dt
import json
from types import SimpleNamespace

import pytest
from databricks.sdk.errors import NotFound

from simulator.deliver import (
    corrections_for,
    day_of,
    deliver_corrections,
    deliver_day,
    files_of_day,
)
from simulator.run import write_simulation


@pytest.fixture(scope="module")
def folder(tmp_path_factory, inputs, simulation):
    path = tmp_path_factory.mktemp("deliver") / "run"
    write_simulation(path, inputs, simulation, {})
    return path


class FakeFiles:
    """Stands in for a Databricks volume."""

    def __init__(self):
        self.stored, self.uploads = {}, 0

    def get_metadata(self, path):
        if path not in self.stored:
            raise NotFound(path)
        return SimpleNamespace(content_length=len(self.stored[path]))

    def upload(self, path, content, overwrite):
        self.stored[path] = content.read()
        self.uploads += 1


@pytest.fixture
def client():
    return SimpleNamespace(files=FakeFiles())


def all_days(config):
    return [config.start_date + dt.timedelta(days=n) for n in range(config.days)]


def test_every_file_belongs_to_exactly_one_day(folder, config):
    by_day = [p for day in all_days(config) for p in files_of_day(folder, config.start_date, day)]
    everything = list((folder / "landing").rglob("*.json"))
    assert len(by_day) == len(set(by_day)) == len(everything)


def test_a_day_never_holds_a_flight_from_a_later_day(folder, config):
    for day in all_days(config)[::7]:
        for path in files_of_day(folder, config.start_date, day):
            times = [json.loads(line)["event_time"] for line in path.read_text().splitlines()]
            assert max(times)[:10] <= day.isoformat(), path.name


def test_midnight_file_and_history_go_to_the_right_day(tmp_path, config):
    start = config.start_date
    midnight = tmp_path / "readings/date=2026-01-06/readings_20260106T0000Z_b.json"
    assert day_of(midnight, start) == dt.date(2026, 1, 5)
    assert day_of(tmp_path / "history/history_YYZ.json", start) == start
    daily = tmp_path / "asset_events/date=2026-01-09/asset_events.json"
    assert day_of(daily, start) == dt.date(2026, 1, 9)


def test_delivering_twice_sends_nothing_new(folder, config, client):
    day = all_days(config)[3]
    sent, skipped = deliver_day(client, folder, "/landing", config.start_date, day)
    assert sent > 0 and skipped == 0
    assert deliver_day(client, folder, "/landing", config.start_date, day) == (0, sent)
    assert client.files.uploads == sent


def test_a_half_uploaded_file_is_sent_again(folder, config, client):
    day = all_days(config)[3]
    deliver_day(client, folder, "/landing", config.start_date, day)
    broken = next(iter(client.files.stored))
    whole = client.files.stored[broken]
    client.files.stored[broken] = whole[:10]
    assert deliver_day(client, folder, "/landing", config.start_date, day)[0] == 1
    assert client.files.stored[broken] == whole


def test_the_answers_are_never_delivered(folder, config, client):
    for day in all_days(config):
        deliver_day(client, folder, "/landing", config.start_date, day)
    folders = {path.split("/")[2] for path in client.files.stored}
    assert folders == {"readings", "history", "asset_events", "maintenance_events"}
    assert not any(b"failure_cycle" in content for content in client.files.stored.values())


def test_corrections_land_on_the_day_they_repair(folder, config, client, simulation):
    """Same simulated day, so running that day again finds them among its own files."""
    log = simulation.delivery.log
    bad = log.loc[log["fault_type"] == "unit_drift", "event_date"].iloc[0]
    expected = corrections_for(folder, bad)
    assert expected
    assert deliver_corrections(client, folder, "/landing", bad) == len(expected)
    assert len(client.files.stored) == len(expected)
    for path in client.files.stored:
        assert path.startswith(f"/landing/corrections/date={bad}/")
        name = folder / "landing" / path.removeprefix("/landing/")
        assert day_of(name, config.start_date) == bad


def test_a_good_day_has_no_corrections(folder, config):
    assert corrections_for(folder, config.start_date) == []
