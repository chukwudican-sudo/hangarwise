"""Write the simulated data as files, exactly as the contracts in docs/contracts/ describe."""

import hashlib
import io
import json
from pathlib import Path

import pandas as pd

from simulator.readings import READING_COLUMNS


def to_json_lines(table: pd.DataFrame) -> bytes:
    """One JSON object per line. Times as 2026-01-05T13:02:11Z, missing values as null."""
    table = table.copy()
    for name in table.columns:
        if pd.api.types.is_datetime64_any_dtype(table[name]):
            table[name] = table[name].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    text = table.to_json(orient="records", lines=True, double_precision=10)
    return text.encode()


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def write_readings(folder: Path, rows: pd.DataFrame) -> int:
    """One file per delivery. Returns the number of files."""
    unannounced = [name for name in rows.columns if name not in (*READING_COLUMNS, "file")]
    files = 0
    for name, part in rows.groupby("file", sort=True):
        part = part.drop(columns="file")
        # A surprise column only exists in the files it was added to, not as an empty column in all.
        part = part.drop(columns=[c for c in unannounced if part[c].isna().all()])
        _write(folder / name, to_json_lines(part))
        files += 1
    return files


def write_history(folder: Path, history: pd.DataFrame, base: pd.Series) -> int:
    """Flights from before day 1, one file per base."""
    for code, part in history.groupby(base.to_numpy(), sort=True):
        _write(folder / "history" / f"history_{code}.json", to_json_lines(part))
    return base.nunique()


def write_daily(folder: Path, kind: str, events: pd.DataFrame) -> int:
    """One file per day for asset_events or maintenance_events."""
    events = events.assign(event_time=pd.to_datetime(events["event_time"]))
    if "engine_install_time" in events:
        events["engine_install_time"] = pd.to_datetime(events["engine_install_time"])
    # Events from before the first day (the starting fleet) are delivered on that first day.
    first = pd.Timestamp(events.attrs["start_date"])
    date = events["event_time"].dt.normalize().clip(lower=first)
    for day, part in events.groupby(date.to_numpy(), sort=True):
        name = f"{kind}/date={pd.Timestamp(day):%Y-%m-%d}/{kind}.json"
        _write(folder / name, to_json_lines(part))
    return date.nunique()


def write_corrections(folder: Path, corrections: dict[str, pd.DataFrame]) -> None:
    """Right values for the problems that stop the pipeline. Only delivered when asked for."""
    for fault_id, rows in corrections.items():
        _write(folder / f"{fault_id}.json", to_json_lines(rows))


def deliver_correction(folder: Path, landing: Path, fault_id: str, arrival: pd.Timestamp) -> Path:
    """Let the corrected file for one problem land, the way a supplier re-sends a bad file.

    folder: the simulated run. landing: the landing folder it should arrive in.
    """
    content = (folder / "corrections" / f"{fault_id}.json").read_bytes()
    name = f"corrections/date={arrival:%Y-%m-%d}/corrections_{arrival:%Y%m%dT%H%M}Z.json"
    if (landing / name).exists():
        raise FileExistsError(f"Another correction already landed at {arrival}")
    _write(landing / name, content)
    return landing / name


def to_parquet(table: pd.DataFrame) -> bytes:
    """Parquet that Spark can read: times in UTC with microseconds. Spark refuses nanoseconds."""
    table = table.copy()
    for name in table.columns:
        if pd.api.types.is_datetime64_any_dtype(table[name]):
            utc = pd.to_datetime(table[name], utc=True)
            table[name] = utc.astype("datetime64[us, UTC]")
    buffer = io.BytesIO()
    table.to_parquet(buffer, index=False)
    return buffer.getvalue()


def fingerprint(folder: Path) -> str:
    """Hash of every file and its name. Equal fingerprints mean byte-identical output."""
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and p.name != "manifest.json"):
        digest.update(str(path.relative_to(folder)).encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def write_manifest(folder: Path, details: dict) -> None:
    """What this run is and how to make it again."""
    content = details | {"fingerprint": fingerprint(folder)}
    _write(folder / "manifest.json", (json.dumps(content, indent=2) + "\n").encode())
