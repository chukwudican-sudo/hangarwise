"""The final exam: NASA's official test engines. Used once.

  python -m ml.official_test

Every choice about the model was made on train and validation engines. This script trains that final
model, predicts the last recorded flight of all 707 test engines, and only then opens the answers.

It can be run again only with exactly the same code and data, which gives the same numbers. If
anything about the model has changed, it refuses. Otherwise it would be tempting to keep changing
things until the score looks good, and then the score would mean nothing.
"""

import hashlib
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from ml.baselines import AverageLife, HealthIndexLine
from ml.metrics import nasa_score, report_by, rmse
from ml.model import RulModel
from ml.training_data import OUTPUT
from pipelines.features import make_features
from pipelines.gold import load_reference
from pipelines.local_spark import local_spark
from simulator.config import load_config
from simulator.source import REPO, download, load_official_test, load_official_test_rul

RESULTS = REPO / "docs" / "official-test-results.json"
REPORT = REPO / "docs" / "official-test-report.md"
# The usual cap in published work on this data.
CAP = 125


def fingerprint(models: list[RulModel], data: pd.DataFrame) -> str:
    """Identifies the trained models and the data they were made from."""
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory() as folder:
        for number, model in enumerate(models):
            path = Path(folder) / str(number)
            model.save(path)
            for file in sorted(path.iterdir()):
                digest.update(file.read_bytes())
    digest.update(pd.util.hash_pandas_object(data, index=False).to_numpy().tobytes())
    return digest.hexdigest()[:16]


def check_not_used(results: Path, model: str) -> None:
    if results.exists():
        before = json.loads(results.read_text())["fingerprint"]
        if before != model:
            raise PermissionError(
                f"The official test engines were already used for model {before}. This is another"
                f" model ({model}), and testing it too would turn the exam into practice."
            )


def test_features() -> pd.DataFrame:
    """The last recorded flight of every test engine, with its features."""
    readings, models = load_official_test(), {s: m for m, s in load_config().engine_models}
    number = readings["unit"].astype(str).str.zfill(3)
    readings["engine_lifecycle_id"] = "TEST-" + readings["subset"] + "-" + number
    readings["engine_model"] = readings["subset"].map(models)
    with tempfile.TemporaryDirectory() as work:
        spark = local_spark(Path(work), "assetiq-official-test", cores=4)
        spark.sparkContext.setLogLevel("ERROR")
        table = spark.createDataFrame(readings.drop(columns=["subset", "unit"]))
        made = make_features(table, None, list(load_reference().levels), []).toPandas()
        spark.stop()
    last = made.sort_values("cycle").groupby("engine_lifecycle_id").tail(1)
    return last.sort_values("engine_lifecycle_id", ignore_index=True)


def main() -> int:
    download()
    data = pd.read_parquet(OUTPUT)
    train = data[data["partition"] == "train"].reset_index(drop=True)
    calibration = data[data["partition"] == "calibration"].reset_index(drop=True)
    operational = RulModel().fit(train).calibrate(calibration)
    benchmark = RulModel(cap=CAP).fit(train)
    print_of = fingerprint([operational, benchmark], data)
    try:
        check_not_used(RESULTS, print_of)
    except PermissionError as error:
        print(error)
        return 1

    table = test_features()
    predictions = {
        "model": operational.predict(table),
        AverageLife.name: AverageLife().fit(train).predict(table),
        HealthIndexLine.name: HealthIndexLine().fit(train).predict(table),
    }
    capped = benchmark.predict(table)["point"].to_numpy()

    # Only now the answers.
    truth = load_official_test_rul()
    key = "TEST-" + truth["subset"] + "-" + truth["unit"].astype(str).str.zfill(3)
    rul = table["engine_lifecycle_id"].map(dict(zip(key, truth["true_rul"], strict=True)))
    facts = table[["engine_model"]].assign(rul=rul)
    reports = [
        report_by(pd.concat([facts, predicted], axis=1)).assign(predictor=name)
        for name, predicted in predictions.items()
    ]
    uncapped = pd.concat(reports)
    subset = table["engine_lifecycle_id"].str[5:10]
    true_capped = np.minimum(rul, CAP)
    comparison = {
        name: {
            "engines": int(mine.sum()),
            "rmse": rmse(true_capped[mine], capped[mine]),
            "nasa_score": nasa_score(true_capped[mine], capped[mine]),
        }
        for name, mine in [(s, (subset == s).to_numpy()) for s in sorted(subset.unique())]
    }
    result = {
        "fingerprint": print_of,
        "uncapped": json.loads(uncapped.to_json(orient="records", double_precision=4)),
        "capped_benchmark": comparison,
    }
    RESULTS.write_text(json.dumps(result, indent=2) + "\n")
    write_report(uncapped, comparison, print_of)
    print(f"wrote {REPORT.relative_to(REPO)}")
    return 0


def weak_spots(uncapped: pd.DataFrame) -> list[str]:
    """Every group and measure in which the model lost to a baseline. Written out, not hidden."""
    found = []
    for (_, group), rows in uncapped.groupby(["split", "group"], sort=False):
        by = rows.set_index("predictor")
        for measure, words in (("rmse", "RMSE"), ("pinball_p10", "P10 loss")):
            ours = by.at["model", measure]
            for other in by.index.drop("model"):
                theirs = by.at[other, measure]
                if theirs < ours:
                    found.append(
                        f"- **{group}**, {words}: {ours:.1f} for the model, {theirs:.1f} for the"
                        f" {other}"
                    )
    return found or ["Nowhere, in any of the groups above."]


def write_report(uncapped: pd.DataFrame, comparison: dict, print_of: str) -> None:
    lines = [
        "# Official test results",
        "",
        "NASA C-MAPSS simulated engine data. Generated by `python -m ml.official_test`. Don't edit"
        " it.",
        "",
        "One prediction for each of NASA's 707 official test engines, made at its last recorded"
        " flight. These engines were used once, after every choice about the model had been made."
        f" Model fingerprint: `{print_of}`.",
        "",
        "## The model that drives the planning",
        "",
        "Errors are in flights, against the true remaining life without any cap.",
        "",
        "| Group | Engines | Predictor | RMSE | P10 loss | Lasted shorter than P10 |"
        " Inside P10 to P90 | Range width |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for (split, group), rows in uncapped.groupby(["split", "group"], sort=False):
        name = {"all": "All engines", "engine_model": group}.get(split, f"{group} flights left")
        for row in rows.itertuples():
            lines.append(
                f"| {name} | {row.rows} | {row.predictor} | {row.rmse:.1f} |"
                f" {row.pinball_p10:.2f} | {row.share_below_p10:.0%} | {row.coverage:.0%} |"
                f" {row.width:.0f} |"
            )
    lines += [
        "",
        "P10 should have 10% of the engines below it, and the range should hold 80%. Within a group"
        " of flights left, those shares can't be expected to match: the groups are made by the"
        " answer, which the model doesn't know.",
        "",
        "## Where a simple baseline did better",
        "",
        *weak_spots(uncapped),
        "",
        "## For comparison with published work",
        "",
        f"Most papers on this data cap the remaining life at {CAP} flights, which makes the task"
        " easier. This separate model is trained and scored that way. It is not used for planning.",
        "",
        "| Subset | Engines | RMSE (capped) | NASA score (capped) |",
        "| --- | --- | --- | --- |",
    ]
    for name, row in comparison.items():
        lines.append(
            f"| {name} | {row['engines']} | {row['rmse']:.2f} | {row['nasa_score']:,.0f} |"
        )
    lines += [
        "",
        "These numbers are not a fair race against papers. This model learned from 60% of NASA's"
        " training engines, because the rest was set aside for tuning and for the maintenance"
        " backtest. Papers usually train on all of them.",
    ]
    REPORT.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
