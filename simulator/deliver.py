"""Deliver one simulated day to Databricks, the way an outside supplier would.

Runs inside Airflow, so it only uses the standard library and the Databricks client. It reads files
that `python -m simulator.run` has already written, and never opens the eval_truth folder.
"""

import datetime as dt
import io
import json
import re
from pathlib import Path

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound

STAMP = re.compile(r"_(\d{8}T\d{4})Z")
FOLDER = re.compile(r"^date=(\d{4}-\d{2}-\d{2})$")


def day_of(path: Path, start: dt.date) -> dt.date:
    """The simulated day whose run loads this file. Must agree with arrival_date in bronze."""
    stamp = STAMP.search(path.name)
    if stamp:
        arrival = dt.datetime.strptime(stamp[1], "%Y%m%dT%H%M")
        # A file that lands at midnight belongs to the day that just ended.
        return (arrival - dt.timedelta(seconds=1)).date()
    for part in path.parts:
        folder = FOLDER.match(part)
        if folder:
            return dt.date.fromisoformat(folder[1])
    # History is delivered once, together with the first day.
    return start


def files_of_day(run_folder: Path, start: dt.date, date: dt.date) -> list[Path]:
    landing = run_folder / "landing"
    return [p for p in sorted(landing.rglob("*.json")) if day_of(p, start) == date]


def _same_file_is_there(client: WorkspaceClient, goal: str, size: int) -> bool:
    try:
        return client.files.get_metadata(goal).content_length == size
    except NotFound:
        return False


def deliver_day(
    client: WorkspaceClient, run_folder: Path, target: str, start: dt.date, date: dt.date
) -> tuple[int, int]:
    """Upload one day. Files that are already there are skipped, so a retry is safe.

    target: the landing folder of this run on Databricks. Returns files sent and files skipped.
    """
    files = files_of_day(run_folder, start, date)
    if not files:
        raise FileNotFoundError(f"The simulator made no files for {date}")
    sent = 0
    for path in files:
        content = path.read_bytes()
        goal = f"{target}/{path.relative_to(run_folder / 'landing')}"
        if not _same_file_is_there(client, goal, len(content)):
            client.files.upload(goal, io.BytesIO(content), overwrite=True)
            sent += 1
    return sent, len(files) - sent


def corrections_for(run_folder: Path, date: dt.date) -> list[Path]:
    """Corrected files whose readings are from the given day."""
    found = []
    for path in sorted((run_folder / "corrections").glob("*.json")):
        with path.open() as lines:
            first = json.loads(next(lines))
        if first["event_time"].startswith(date.isoformat()):
            found.append(path)
    return found


def deliver_corrections(
    client: WorkspaceClient, run_folder: Path, target: str, date: dt.date
) -> int:
    """Re-send corrected files for a day that stopped the pipeline. They land late that evening.

    Landing on the same simulated day matters: the day is then simply processed again, and finds the
    corrected rows among its own.
    """
    files = corrections_for(run_folder, date)
    for number, path in enumerate(files):
        arrival = dt.datetime.combine(date, dt.time(23, 59)) - dt.timedelta(minutes=number)
        name = f"corrections/date={date}/corrections_{arrival:%Y%m%dT%H%M}Z.json"
        client.files.upload(f"{target}/{name}", io.BytesIO(path.read_bytes()), overwrite=True)
    return len(files)
