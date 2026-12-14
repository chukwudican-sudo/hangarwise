"""The whole pipeline, the way production runs it: day after day, from files to frozen decisions.

Everything else is tested in parts. This one makes sure the parts fit together: the simulator writes
files, they are delivered one day at a time, the clock decides what comes next, the gate closes on a
bad day, a corrected file arrives, and the pipeline carries on.
"""

import datetime as dt
import shutil
from pathlib import Path

import pytest

from pipelines.clock import Entry, Event, Step, next_step
from pipelines.daily import run_days
from quality.gate import GateClosed
from simulator.deliver import corrections_for, files_of_day
from simulator.policies import fixed_interval
from simulator.run import run_simulation, write_simulation

# Runs as its own job on GitHub: pytest -m smoke
pytestmark = pytest.mark.smoke


@pytest.fixture(scope="module")
def story(spark, make_layout, tmp_path_factory, inputs, config, limits, reference, period):
    """Play a short simulated period and keep the logbook."""
    faults = {
        "unit_drift": {"count": 1},
        "late_arrival": {"count": 90, "delay_hours": {"min": 2, "max": 20}},
    }
    simulation = run_simulation(inputs, config, 5, "backtest", fixed_interval(35), faults)
    folder, layout = tmp_path_factory.mktemp("smoke") / "run", make_layout()
    write_simulation(folder, inputs, simulation, {})
    landing, logbook = Path(layout.landing), []

    def land(path, name):
        (landing / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, landing / name)

    for _ in range(200):
        todo = next_step(logbook, config.start_date, config.days)
        match todo.step:
            case Step.FINISHED:
                break
            case Step.DELIVER:
                for path in files_of_day(folder, config.start_date, todo.date):
                    land(path, path.relative_to(folder / "landing"))
                logbook.append(Entry(todo.date, Event.DELIVERED))
            case Step.PROCESS:
                try:
                    run_days(spark, layout, period, limits, reference, str(todo.date))
                    logbook.append(Entry(todo.date, Event.PROCESSED))
                except GateClosed:
                    logbook.append(Entry(todo.date, Event.GATE_CLOSED))
            case Step.WAIT:
                (path,) = corrections_for(folder, todo.date)
                stamp = f"{todo.date:%Y%m%d}T2359Z"
                land(path, f"corrections/date={todo.date}/corrections_{stamp}.json")
                logbook.append(Entry(todo.date, Event.CORRECTED))
    return layout, logbook, simulation


def test_every_day_is_processed_once_and_in_order(story, config):
    _, logbook, _ = story
    done = [entry.date for entry in logbook if entry.event is Event.PROCESSED]
    assert done == [config.start_date + dt.timedelta(days=n) for n in range(config.days)]


def test_the_bad_day_stopped_the_pipeline_until_it_was_corrected(story):
    _, logbook, simulation = story
    bad = simulation.delivery.log.query("fault_type == 'unit_drift'")["event_date"].iloc[0]
    events = [entry.event for entry in logbook if entry.date == bad]
    assert events == [Event.DELIVERED, Event.GATE_CLOSED, Event.CORRECTED, Event.PROCESSED]
    others = [e for e in logbook if e.date != bad and e.event is Event.GATE_CLOSED]
    assert others == []


def test_gold_is_complete_at_the_end(spark, story, config, world):
    layout, _, simulation = story
    flights = spark.table(layout.table("gold", "fact_engine_cycle")).count()
    assert flights == len(simulation.history) + len(simulation.clean)
    frozen = spark.table(layout.table("gold", "decision_snapshot"))
    assert frozen.select("snapshot_date").distinct().count() == config.days
    days = spark.table(layout.table("gold", "fact_aircraft_day")).count()
    assert days == config.days * len(world.aircraft)


def test_gold_holds_the_corrected_temperatures(spark, story, simulation):
    """After the fix, no engine may look 44 percent colder than it was."""
    layout, _, _ = story
    features = spark.table(layout.table("gold", "engine_features")).toPandas()
    assert features["sensor_02_z"].abs().max() < 60
