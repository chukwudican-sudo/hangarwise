"""The simulated clock: which day comes next, and what has to happen for it.

The decision is a pure function of the logbook table pipeline_runs. Nothing is remembered anywhere
else, so an interrupted or even a wiped Airflow continues at exactly the right point.
"""

import datetime as dt
from dataclasses import dataclass
from enum import StrEnum

from databricks.sdk import WorkspaceClient

from pipelines.workspace import CATALOG, run_sql


class Event(StrEnum):
    DELIVERED = "delivered"
    PROCESSED = "processed"
    GATE_CLOSED = "gate_closed"
    CORRECTED = "corrected"
    FAILED = "failed"


class Step(StrEnum):
    DELIVER = "deliver"
    PROCESS = "process"
    WAIT = "wait"
    FINISHED = "finished"


@dataclass(frozen=True)
class Next:
    step: Step
    date: dt.date | None


@dataclass(frozen=True)
class Entry:
    date: dt.date
    event: Event


def next_step(logbook: list[Entry], start: dt.date, days: int) -> Next:
    """What to do now. logbook: all entries, oldest first."""
    newest: dict[dt.date, Event] = {}
    processed = set()
    for entry in logbook:
        newest[entry.date] = entry.event
        if entry.event is Event.PROCESSED:
            # Once processed, always processed. Looking at an old day again doesn't undo it.
            processed.add(entry.date)
    for number in range(days):
        date = start + dt.timedelta(days=number)
        if date in processed:
            continue
        match newest.get(date):
            case None:
                return Next(Step.DELIVER, date)
            case Event.GATE_CLOSED:
                return Next(Step.WAIT, date)
            case _:
                return Next(Step.PROCESS, date)
    return Next(Step.FINISHED, None)


def _quoted(text: str | None) -> str:
    """Text as a SQL value. Details can hold error messages with any character in them."""
    if text is None:
        return "NULL"
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


class Logbook:
    """Reads and writes pipeline_runs through the SQL warehouse."""

    def __init__(self, client: WorkspaceClient, warehouse_id: str, prefix: str, run: str):
        """prefix: "dev_" or "". run: the simulated fleet, for example backtest_seed1."""
        self.client, self.warehouse_id, self.run = client, warehouse_id, run
        self.table = f"{CATALOG}.{prefix}gold.pipeline_runs"

    def create(self) -> None:
        self._sql(
            f"CREATE TABLE IF NOT EXISTS {self.table} (simulated_run STRING, simulated_date DATE,"
            " event STRING, run_id STRING, databricks_run_id BIGINT, recorded_at TIMESTAMP,"
            " details STRING)"
        )

    def entries(self) -> list[Entry]:
        rows = self._sql(
            f"SELECT simulated_date, event FROM {self.table}"
            f" WHERE simulated_run = {_quoted(self.run)} ORDER BY recorded_at"
        )
        return [Entry(dt.date.fromisoformat(date), Event(event)) for date, event in rows]

    def write(
        self,
        date: dt.date,
        event: Event,
        run_id: str,
        databricks_run_id: int | None = None,
        details: str | None = None,
    ) -> None:
        """Add one row. Writing the same thing twice, for example on a retry, adds nothing."""
        self._sql(
            f"MERGE INTO {self.table} t USING (SELECT {_quoted(self.run)} AS simulated_run,"
            f" DATE'{date}' AS simulated_date, {_quoted(event.value)} AS event,"
            f" {_quoted(run_id)} AS run_id) s"
            " ON t.simulated_run = s.simulated_run AND t.simulated_date = s.simulated_date"
            " AND t.event = s.event AND t.run_id = s.run_id"
            " WHEN NOT MATCHED THEN INSERT (simulated_run, simulated_date, event, run_id,"
            " databricks_run_id, recorded_at, details) VALUES (s.simulated_run, s.simulated_date,"
            f" s.event, s.run_id, {databricks_run_id or 'NULL'}, current_timestamp(),"
            f" {_quoted(details[:2000] if details else None)})"
        )

    def _sql(self, statement: str) -> list[list[str]]:
        return run_sql(self.client, self.warehouse_id, statement)
