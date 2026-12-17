"""The day-by-day reading of the logbook, on a made-up logbook."""

import pandas as pd
import pytest

from benchmarks.pipeline_speed import days, summary


def logbook(*rows) -> pd.DataFrame:
    table = pd.DataFrame(rows, columns=["simulated_date", "event", "databricks_run_id", "at"])
    table["recorded_at"] = pd.to_datetime("2026-12-14 " + table.pop("at"))
    return table


EVENTS = logbook(
    ("2026-01-01", "delivered", None, "10:00:00"),
    ("2026-01-01", "processed", "11", "10:02:00"),
    # Later events of a finished day don't change its time.
    ("2026-01-01", "scored", "12", "10:30:00"),
    ("2026-01-02", "delivered", None, "11:00:00"),
    ("2026-01-02", "gate_closed", "21", "11:02:00"),
    ("2026-01-02", "corrected", None, "11:20:00"),
    ("2026-01-02", "processed", "22", "11:23:00"),
    # Landed but never processed: not a finished day.
    ("2026-01-03", "delivered", None, "12:00:00"),
)


def test_a_day_is_measured_from_its_files_to_gold():
    first, second = days(EVENTS)
    assert first == {
        "date": "2026-01-01",
        "landing_to_gold_s": 120,
        "waited_for_correction_s": 0,
        "databricks_run_id": 11,
    }
    # The stopped day counts from the corrected file; the wait for it is kept apart.
    assert second["landing_to_gold_s"] == 180
    assert second["waited_for_correction_s"] == 1200
    assert second["databricks_run_id"] == 22


def test_the_summary_leaves_stopped_days_out_of_the_times_but_counts_their_flights():
    rows = days(EVENTS)
    rows[0] |= {"job_s": 100.0, "setup_s": 3.0, "execution_s": 90.0, "flights": 450}
    rows[1] |= {"job_s": 300.0, "setup_s": 5.0, "execution_s": 110.0, "flights": 550}
    result = summary(rows)
    assert (result["days"], result["days_stopped_by_the_gate"]) == (2, 1)
    assert result["landing_to_gold_s"] == {"median": 120, "min": 120, "max": 120}
    assert result["job_s"]["median"] == 100.0
    assert result["flights_per_second_of_work"] == pytest.approx(1000 / 200)
