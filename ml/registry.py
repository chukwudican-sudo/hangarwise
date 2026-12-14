"""Champion and challenger in the Unity Catalog model registry.

Every training run registers a new version as the challenger. It becomes champion only if it is
better on the calibration fleets. Both models are judged on the same engines, at the same moment, by
the same code, so an old number from an old run never decides anything.
"""

import tempfile
from dataclasses import dataclass
from pathlib import Path

import mlflow
import pandas as pd
from mlflow import MlflowClient
from mlflow.exceptions import MlflowException

from ml.evaluate import compare, headline
from ml.model import RulModel

ARTIFACT = "rul_model"


@dataclass(frozen=True)
class Verdict:
    promote: bool
    reason: str


def judge(challenger: dict[str, float], champion: dict[str, float] | None) -> Verdict:
    """Is the challenger better? The planner relies on P10, so P10 decides.

    It also must not get worse where it matters most, in the last 25 flights, and its P10 must still
    mean roughly what it says.
    """
    if not 0.05 <= challenger["val_share_below_p10"] <= 0.15:
        share = challenger["val_share_below_p10"]
        return Verdict(False, f"P10 isn't a P10: {share:.0%} of the engines lasted shorter")
    if champion is None:
        return Verdict(True, "there is no champion yet")
    loss, old = challenger["val_pinball_p10"], champion["val_pinball_p10"]
    if loss >= old:
        return Verdict(False, f"P10 loss {loss:.3f} isn't better than the champion's {old:.3f}")
    close, old_close = challenger["val_pinball_p10_close"], champion["val_pinball_p10_close"]
    if close > old_close * 1.02:
        return Verdict(False, f"worse close to failure: {close:.3f} against {old_close:.3f}")
    return Verdict(True, f"P10 loss {loss:.3f} beats the champion's {old:.3f}")


def model_files(folder: Path) -> Path:
    """Where MLflow put our files inside a downloaded model."""
    found = [path.parent for path in folder.rglob("details.json")]
    if len(found) != 1:
        raise FileNotFoundError(f"Expected one model in {folder}, found {len(found)}")
    return found[0]


class Registry:
    def __init__(self, name: str, client: MlflowClient | None = None):
        """name: catalog.schema.model, for example assetiq.dev_ml.rul_model."""
        self.name = name
        self.client = client or MlflowClient(registry_uri="databricks-uc")

    def version_of(self, alias: str) -> int | None:
        try:
            return int(self.client.get_model_version_by_alias(self.name, alias).version)
        except MlflowException as error:
            if error.error_code in ("RESOURCE_DOES_NOT_EXIST", "INVALID_PARAMETER_VALUE"):
                return None
            raise

    def load(self, version: int) -> RulModel:
        # By registered version, not by training run. The login that predicts may use the model, but
        # it can't open the trainer's experiment.
        with tempfile.TemporaryDirectory() as folder:
            path = mlflow.artifacts.download_artifacts(
                artifact_uri=f"models:/{self.name}/{version}", dst_path=folder
            )
            return RulModel.load(model_files(Path(path)))

    def decide(
        self, version: int, challenger: RulModel, train: pd.DataFrame, calibration: pd.DataFrame
    ) -> Verdict:
        """Make a new version the challenger, compare it with the champion, and maybe promote it."""
        self.client.set_registered_model_alias(self.name, "challenger", version)
        current = self.version_of("champion")
        champion = None
        if current is not None:
            champion = headline(compare(self.load(current), train, calibration))
        verdict = judge(headline(compare(challenger, train, calibration)), champion)
        self.client.set_model_version_tag(self.name, str(version), "verdict", verdict.reason)
        if verdict.promote:
            self.client.set_registered_model_alias(self.name, "champion", version)
        return verdict
