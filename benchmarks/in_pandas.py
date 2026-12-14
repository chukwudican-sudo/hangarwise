"""The simple pandas version of silver and the features, to compare Spark with.

  python -m benchmarks.in_pandas <fleet folder> <output folder>

It follows the same rules as pipelines/silver_readings.py, quality/checks.py (empty and stuck
sensors) and pipelines/features.py, and a test proves that the results are equal. Everything is in
memory at once, the way most people would write it first.
"""

import io
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from pipelines.bronze import READING_COLUMNS, READING_FEEDS, SENSORS
from pipelines.features import ALTITUDES, FEATURE_SENSORS, FEATURES, LONG, SHORT

KEY = ["engine_lifecycle_id", "cycle"]


def read_landing(folder: Path, start: str) -> pd.DataFrame:
    """Every line of every file, with its text, its file and its arrival time."""
    parts = []
    for feed in READING_FEEDS:
        for path in sorted((folder / feed).rglob("*.json")):
            text = path.read_text()
            part = pd.read_json(
                io.StringIO(text), lines=True, convert_dates=False, precise_float=True
            )
            part = part.reindex(columns=READING_COLUMNS)
            stamp = path.stem.split("_")[1].removesuffix("Z") if feed != "history" else start
            part["raw"] = text.splitlines()
            part["feed"] = feed
            part["source_file"] = str(path.relative_to(folder))
            part["arrival_time"] = pd.Timestamp(stamp)
            parts.append(part)
    table = pd.concat(parts, ignore_index=True)
    table["event_time"] = pd.to_datetime(table["event_time"], format="%Y-%m-%dT%H:%M:%SZ")
    return table


def judge(versions: pd.DataFrame) -> pd.DataFrame:
    """Keep one version of every reading, and say why the others aren't used."""
    correction = versions["feed"] == "corrections"
    # The newest correction wins, but for normal rows it is the earliest that wins. All corrections
    # are below zero here, so they also come before every normal row.
    newest_first = -versions["arrival_time"].astype("int64").where(correction, 0)
    ordered = versions.assign(newest_first=newest_first).sort_values(
        [*KEY, "newest_first", "arrival_time", "source_file", "raw"], ignore_index=True
    )
    spare = ordered.duplicated(KEY).to_numpy()
    kept = ordered[~spare].set_index(KEY)
    others = ordered[spare]
    winner = kept.loc[pd.MultiIndex.from_frame(others[KEY])].reset_index()

    values = [name for name in READING_COLUMNS if name not in KEY]
    mine, best = others[values].reset_index(drop=True), winner[values]
    same = ((mine == best) | (mine.isna() & best.isna())).all(axis=1).to_numpy()
    corrected = (winner["feed"] == "corrections").to_numpy()
    ordered["reason"] = None
    ordered.loc[spare, "reason"] = np.select(
        [same, corrected], ["exact_duplicate", "replaced_by_correction"], "conflicting_duplicate"
    )
    ordered["kept_file"] = ordered["source_file"]
    ordered.loc[spare, "kept_file"] = winner["source_file"].to_numpy()
    # Only rows that aren't used need their original text.
    ordered["raw"] = ordered["raw"].where(spare)
    return ordered[[*READING_COLUMNS, "arrival_time", "source_file", "reason", "kept_file", "raw"]]


def find_flags(
    readings: pd.DataFrame, lively: set[tuple[str, str]], stuck_after: int
) -> pd.DataFrame:
    """Every empty or stuck sensor value. readings must be in order of engine and cycle."""
    found = []
    for sensor in SENSORS:
        values = readings[sensor]
        found.append(readings.loc[values.isna(), KEY].assign(sensor=sensor, reason="dropout"))
        models = [model for model, name in lively if name == sensor]
        present = readings[values.notna() & readings["engine_model"].isin(models)]
        before = present.groupby("engine_lifecycle_id")[sensor].shift()
        changed = present[sensor] != before
        # Number the stretches of equal values: the number goes up each time the value changes.
        stretch = changed.cumsum()
        length = stretch.map(stretch.value_counts())
        stuck = (length >= stuck_after) & ~changed
        found.append(present.loc[stuck, KEY].assign(sensor=sensor, reason="stuck"))
    return pd.concat(found, ignore_index=True)


def _windows(table: pd.DataFrame, flights: int):
    """The last flights by cycle number, so that a missing flight still counts as a place."""
    # pandas only has such windows for times, so cycle 7 becomes second 7.
    timed = table.assign(_second=pd.to_datetime(table["cycle"], unit="s"))
    return timed.groupby("engine_lifecycle_id", sort=False).rolling(f"{flights}s", on="_second")


def make_features(readings: pd.DataFrame, flags: pd.DataFrame, levels: list[tuple]) -> pd.DataFrame:
    """One row of features per flight. readings must be in order of engine and cycle."""
    table = readings[[*KEY, "engine_model"]].copy()
    gaps = np.abs(readings["setting_1"].to_numpy()[:, None] - np.array(ALTITUDES))
    table["regime"] = gaps.argmin(axis=1)

    useful = flags[flags["sensor"].isin(FEATURE_SENSORS)].drop_duplicates([*KEY, "sensor"])
    row = pd.Series(np.arange(len(table)), index=pd.MultiIndex.from_frame(table[KEY]))
    healthy = pd.DataFrame(levels, columns=["engine_model", "regime", "sensor", "mean", "spread"])
    healthy = healthy.pivot(index=["engine_model", "regime"], columns="sensor")
    condition = pd.MultiIndex.from_frame(table[["engine_model", "regime"]])
    table["bad"] = 0
    for sensor in FEATURE_SENSORS:
        values = readings[sensor].to_numpy(dtype=float).copy()
        mine = useful[useful["sensor"] == sensor]
        at = row.loc[pd.MultiIndex.from_frame(mine[KEY])].to_numpy()
        values[at] = np.nan
        table.iloc[at, table.columns.get_loc("bad")] += 1
        mean = healthy["mean"][sensor].reindex(condition).to_numpy()
        spread = healthy["spread"][sensor].reindex(condition).to_numpy()
        table[sensor] = (values - mean) / np.where(spread == 0, np.nan, spread)

    result = {f"{s}_z": table[s] for s in FEATURE_SENSORS}
    short, long = _windows(table, SHORT), _windows(table, LONG)
    for sensor in FEATURE_SENSORS:
        result[f"{sensor}_mean_{SHORT}"] = short[sensor].mean().to_numpy()
        result[f"{sensor}_mean_{LONG}"] = long[sensor].mean().to_numpy()
        result[f"{sensor}_sd_{LONG}"] = long[sensor].std().to_numpy()
        result[f"{sensor}_slope_{LONG}"] = _slope(table, sensor)
    output = pd.concat([table[[*KEY, "engine_model", "regime"]], pd.DataFrame(result)], axis=1)
    output[FEATURES] = output[FEATURES].round(6)
    output["masked_values"] = long["bad"].sum().to_numpy().astype(int)
    return output[[*KEY, "engine_model", "regime", *FEATURES, "masked_values"]]


def _slope(table: pd.DataFrame, sensor: str) -> np.ndarray:
    """Trend over the last flights: the slope of a straight line through the values."""
    y = table[sensor]
    x = table["cycle"].astype(float).where(y.notna())
    parts = table[["engine_lifecycle_id", "cycle"]].assign(x=x, y=y, xy=x * y, xx=x * x)
    sums = _windows(parts, LONG)[["x", "y", "xy", "xx"]].sum()
    count = _windows(parts, LONG)["x"].count().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        top = count * sums["xy"] - sums["x"] * sums["y"]
        bottom = count * sums["xx"] - sums["x"] ** 2
        slope = (top / bottom).to_numpy()
    return np.where(count > 1, slope, np.nan)


def run(
    folder: Path,
    output: Path,
    start: str,
    lively: set[tuple[str, str]],
    stuck_after: int,
    levels: list[tuple],
) -> dict[str, float]:
    """The whole way from landing files to features. Returns the seconds per step."""
    output.mkdir(parents=True)
    clock = [time.perf_counter()]
    judged = judge(read_landing(folder, start))
    judged.to_parquet(output / "judged.parquet", index=False)
    clock.append(time.perf_counter())

    engines = pd.read_parquet(folder / "engines.parquet")
    kept = judged[judged["reason"].isna()][[*KEY, "setting_1", *SENSORS]]
    readings = kept.merge(engines, on="engine_lifecycle_id").sort_values(KEY, ignore_index=True)
    flags = find_flags(readings, lively, stuck_after)
    flags.to_parquet(output / "flags.parquet", index=False)
    clock.append(time.perf_counter())

    make_features(readings, flags, levels).to_parquet(output / "features.parquet", index=False)
    clock.append(time.perf_counter())
    return dict(zip(("readings", "flags", "features"), np.diff(clock).tolist(), strict=True))


if __name__ == "__main__":
    from benchmarks.settings import load_settings

    print(json.dumps(run(Path(sys.argv[1]), Path(sys.argv[2]), *load_settings())))
