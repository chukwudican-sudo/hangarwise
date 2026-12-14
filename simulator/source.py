"""Download NASA's C-MAPSS data, check it, and load it as tables.

python -m simulator.source      download into data/cmapss/ (skipped if it is already there)
"""

import hashlib
import io
import time
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import requests

REPO = Path(__file__).resolve().parents[1]
SOURCE_DIR = REPO / "data" / "cmapss"

URL = "https://data.nasa.gov/docs/legacy/CMAPSSData.zip"
# If NASA ever changes the file, the download stops instead of quietly changing every result.
SHA256 = "74bef434a34db25c7bf72e668ea4cd52afe5f2cf8e44367c55a82bfd91a5a34f"

SUBSETS = ("FD001", "FD002", "FD003", "FD004")
SETTINGS = [f"setting_{i}" for i in range(1, 4)]
SENSORS = [f"sensor_{i:02d}" for i in range(1, 22)]
KEYS = ["subset", "unit", "cycle"]

# The six flying conditions in C-MAPSS are told apart by altitude, the first setting, in thousands
# of feet. FD001 and FD003 only fly the first one.
REGIME_ALTITUDES = np.array([0.0, 10.0, 20.0, 25.0, 35.0, 42.0])


def _fetch(attempts: int = 8) -> bytes:
    """Download the file, trying again when NASA's server doesn't answer, which happens often."""
    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(URL, timeout=(15, 120))
            response.raise_for_status()
            return response.content
        except requests.RequestException as error:
            if attempt == attempts:
                raise
            print(f"attempt {attempt} failed ({type(error).__name__}), trying again", flush=True)
            time.sleep(min(5 * attempt, 20))
    raise AssertionError("unreachable")


def download() -> Path:
    """Fetch and unpack the data once. Returns the folder it is in."""
    marker = SOURCE_DIR / "SHA256"
    if marker.exists() and marker.read_text().strip() == SHA256:
        return SOURCE_DIR
    content = _fetch()
    found = hashlib.sha256(content).hexdigest()
    if found != SHA256:
        raise RuntimeError(f"NASA's file has changed: expected {SHA256}, got {found}")
    SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for member in archive.infolist():
            name = Path(member.filename).name
            if name.endswith(".txt"):
                (SOURCE_DIR / name).write_bytes(archive.read(member))
    marker.write_text(SHA256 + "\n")
    return SOURCE_DIR


def _read(kind: str, subset: str) -> pd.DataFrame:
    table = pd.read_csv(
        SOURCE_DIR / f"{kind}_{subset}.txt",
        sep=r"\s+",
        header=None,
        names=["unit", "cycle", *SETTINGS, *SENSORS],
    )
    table.insert(0, "subset", subset)
    return table


def load_train() -> pd.DataFrame:
    """All 709 run-to-failure engines. An engine's last cycle is the one in which it fails."""
    return pd.concat([_read("train", subset) for subset in SUBSETS], ignore_index=True)


def load_official_test() -> pd.DataFrame:
    """The official test engines. Their records stop some time before failure."""
    return pd.concat([_read("test", subset) for subset in SUBSETS], ignore_index=True)


def load_official_test_rul() -> pd.DataFrame:
    """TRUTH: cycles left after the last test record. Final evaluation only."""
    parts = []
    for subset in SUBSETS:
        values = pd.read_csv(SOURCE_DIR / f"RUL_{subset}.txt", header=None, names=["true_rul"])
        values.insert(0, "unit", values.index + 1)
        values.insert(0, "subset", subset)
        parts.append(values)
    return pd.concat(parts, ignore_index=True)


def regime_of(setting_1: pd.Series) -> np.ndarray:
    """Number of the flying condition, 0 to 5: the one with the nearest altitude."""
    distance = np.abs(setting_1.to_numpy()[:, None] - REGIME_ALTITUDES[None, :])
    return distance.argmin(axis=1)


if __name__ == "__main__":
    print(f"NASA C-MAPSS data is ready in {download().relative_to(REPO)}")
