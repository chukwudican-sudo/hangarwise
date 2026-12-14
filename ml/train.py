"""Train the remaining-life model and record everything needed to make it again.

Weekly retraining adds the engines that have really failed in the simulated fleet by that date.
Engines that were swapped early are left out: nobody knows when they would have failed.
"""

import tempfile
from dataclasses import dataclass
from pathlib import Path

import mlflow
import pandas as pd
from mlflow.models import infer_signature

from ml.evaluate import compare, headline
from ml.model import INPUTS, RulModel
from ml.registry import ARTIFACT
from pipelines.features import FEATURES


@dataclass(frozen=True)
class TrainingSet:
    train: pd.DataFrame
    # Simulated fleets of validation engines, flown until they failed
    calibration: pd.DataFrame
    # How many engines came from the simulated fleet
    fleet_engines: int


def with_fleet_failures(
    table: pd.DataFrame, fleet: pd.DataFrame, observed: pd.DataFrame, date: str
) -> TrainingSet:
    """Add fleet engines whose failure was known by the given simulated date.

    table: labels.training_features. fleet: gold.engine_features. observed: observed_failures.
    """
    known = observed[pd.to_datetime(observed["known_date"]) <= pd.Timestamp(date)]
    # Lock-review safeguard 1. An engine that was swapped at cycle 180 would have failed later.
    # Calling 180 its failure point would teach the model that healthy engines are about to fail.
    failed = known[known["failed"] & ~known["right_censored"]]
    life = failed.set_index("engine_lifecycle_id")["cycles"]
    mine = fleet[fleet["engine_lifecycle_id"].isin(life.index)].copy()
    mine["rul"] = mine["engine_lifecycle_id"].map(life) - mine["cycle"]
    if (mine["rul"] < 0).any():
        raise ValueError("A fleet engine flew after its recorded failure")
    mine["source_engine"] = mine["engine_lifecycle_id"]
    facts = ["engine_lifecycle_id", "source_engine", "engine_model", "rul"]
    columns = [*facts, *[c for c in INPUTS if c in fleet]]
    train = table[table["partition"] == "train"]
    return TrainingSet(
        train=pd.concat([train[columns], mine[columns]], ignore_index=True),
        calibration=table[table["partition"] == "calibration"].reset_index(drop=True),
        fleet_engines=mine["engine_lifecycle_id"].nunique(),
    )


class _ForMlflow(mlflow.pyfunc.PythonModel):
    """Lets MLflow's standard tools load and call the model."""

    def load_context(self, context):
        self.model = RulModel.load(Path(context.artifacts["files"]))

    def predict(self, context, model_input, params=None):
        return self.model.predict(model_input)[["point", "p10", "p50", "p90"]]


def train_and_log(data: TrainingSet, versions: dict[str, str], registered_name: str | None):
    """Fit, calibrate, evaluate and log one model. Returns it with its registry version.

    versions: what it was trained on, for example the Delta versions of the tables.
    """
    with mlflow.start_run() as run, tempfile.TemporaryDirectory() as folder:
        model = RulModel().fit(data.train).calibrate(data.calibration)
        comparison = compare(model, data.train, data.calibration)
        mlflow.log_params(
            model.settings
            | versions
            | {
                "seed": model.seed,
                "train_engines": data.train["engine_lifecycle_id"].nunique(),
                "fleet_engines": data.fleet_engines,
                "calibration_engines": data.calibration["source_engine"].nunique(),
            }
        )
        mlflow.log_metrics(headline(comparison))
        table = model.predict(data.calibration)
        mlflow.log_metric("val_quantiles_fixed", float(table["fixed"].mean()))
        mlflow.log_dict({"features": INPUTS}, "features.json")
        mlflow.log_text(comparison.to_csv(index=False), "validation_report.csv")

        files = Path(folder) / "files"
        model.save(files)
        sample = data.calibration.head(5)
        # What a caller has to provide. The model makes its own extra columns from engine_model.
        example = sample[["engine_model", "cycle", *FEATURES]].astype({"cycle": "int64"})
        info = mlflow.pyfunc.log_model(
            name=ARTIFACT,
            python_model=_ForMlflow(),
            artifacts={"files": str(files)},
            signature=infer_signature(example, table[["point", "p10", "p50", "p90"]].head(5)),
            registered_model_name=registered_name,
        )
        version = info.registered_model_version
        return model, (int(version) if version else None), run.info.run_id
