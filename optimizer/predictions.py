"""Predictions for a simulated world, ready before any policy runs.

  python -m optimizer.predictions --partition validation --seeds 401-410
  python -m optimizer.predictions --partition backtest --seeds 1001-1020

A prediction after flight 57 depends only on that engine's flights 1 to 57. Which policy is running
doesn't matter, and neither does the date. So the features of every engine life are made once per
world, with the same code as the real pipeline, and looked up afterwards.

Two ways to predict:
  Frozen    the model as it was before day 1, never retrained
  Retrained a new model every seventh day, with the failures this policy has seen. It replaces the
            old model only if it is better, by the same rule as the real pipeline
"""

import argparse
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
from pyspark.sql import SparkSession

from ml.evaluate import compare, headline
from ml.model import RulModel
from ml.registry import judge
from ml.train import with_fleet_failures
from ml.training_data import OUTPUT as TRAINING_TABLE
from pipelines.features import FEATURES, make_features
from pipelines.gold import load_reference
from pipelines.local_spark import local_spark
from simulator.config import SimulationConfig, load_config
from simulator.fleet import FLYING, WAITING, FleetView
from simulator.partitions import only
from simulator.readings import ReadingMaker
from simulator.run import Inputs, load_inputs
from simulator.source import REPO
from simulator.world import World, build_world

FOLDER = REPO / "data" / "backtest"
# No sensible policy gives one aircraft more engines than this in 90 days. One that does gets an
# error, not a made-up prediction.
MOST_INSTALLS = 6
RETRAIN_EVERY = 7
KEY = ["engine_lifecycle_id", "cycle"]


def world_of(inputs: Inputs, config: SimulationConfig, partition: str, seed: int) -> World:
    engines = only(inputs.engines, partition, inputs.partitions)
    lives = engines.groupby(["subset", "unit"])["cycle"].max().rename("life").reset_index()
    return build_world(config, seed, partition, lives)


def all_flights(world: World, most_installs: int = MOST_INSTALLS) -> pd.DataFrame:
    """Every flight any policy could see: aircraft, install_number, cycle and empty extras."""
    truth = world.truth[world.truth["install_number"] <= most_installs]
    number = pd.Series(world.aircraft.index, index=world.aircraft["aircraft_id"])
    simulated = world.flights[world.flights["day"] >= 0]
    most = int(simulated.groupby("aircraft").size().max())
    length = np.minimum(truth["failure_cycle"], truth["start_cycle"] + most).to_numpy()
    rows = np.repeat(np.arange(len(truth)), length)
    return pd.DataFrame(
        {
            "aircraft": number.loc[truth["aircraft_id"]].to_numpy()[rows],
            "install_number": truth["install_number"].to_numpy()[rows],
            "engine_serial": "",
            "cycle": np.arange(len(rows)) - np.repeat(np.cumsum(length) - length, length) + 1,
            "event_time": np.datetime64(world.config.start_date, "s"),
        }
    )


def world_features(spark: SparkSession, inputs: Inputs, world: World, levels: list[tuple]):
    """Features of every flight any policy could see. Holds no failure points and no NASA names."""
    engines = only(inputs.engines, world.partition, inputs.partitions)
    flights = ReadingMaker(world, engines, inputs.stats).make(all_flights(world))
    model = world.aircraft.set_index("aircraft_id")["engine_model"]
    flights["engine_model"] = flights["aircraft_id"].map(model)
    table = spark.createDataFrame(flights.drop(columns=["event_time", "engine_serial"]))
    made = make_features(table, None, levels, []).select(*KEY, "engine_model", *FEATURES)
    numbers = dict.fromkeys(FEATURES, "float32") | {"cycle": "int32"}
    return made.toPandas().astype(numbers).sort_values(KEY, ignore_index=True)


class Lookup:
    """Finds the rows for "this engine after this many flights" quickly."""

    def __init__(self, table: pd.DataFrame):
        """table: sorted by engine life and cycle, every life complete from cycle 1."""
        lives = table["engine_lifecycle_id"].to_numpy()
        first = np.flatnonzero(np.r_[True, lives[1:] != lives[:-1]])
        self._first = pd.Series(first, index=lives[first])
        self._length = pd.Series(np.diff(np.r_[first, len(lives)]), index=lives[first])
        if not self._first.index.is_unique or not (table["cycle"].to_numpy()[first] == 1).all():
            raise ValueError("The table must be sorted, with every engine life from cycle 1")

    def rows(self, lives: pd.Series, cycles: pd.Series) -> np.ndarray:
        missing = set(lives) - set(self._first.index)
        if missing or (cycles.to_numpy() > self._length.loc[lives].to_numpy()).any():
            raise KeyError(f"No prediction prepared for some flights {sorted(missing)[:3]}")
        return self._first.loc[lives].to_numpy() + cycles.to_numpy() - 1


def _can_be_predicted(view: FleetView) -> pd.DataFrame:
    """Flying aircraft whose engine has flown at least once, so there is something to go by."""
    table = view.aircraft
    return table[(table["status"] == FLYING) & (table["cycles"] > 0)]


class Frozen:
    """One model for the whole period."""

    def __init__(self, features: pd.DataFrame, predictions: pd.DataFrame):
        """predictions: one row for each row of features."""
        self.lookup = Lookup(features)
        self.predictions = predictions[["point", "p10", "p50", "p90"]].reset_index(drop=True)

    def __call__(self, view: FleetView) -> pd.DataFrame:
        now = _can_be_predicted(view)
        rows = self.lookup.rows(now["engine_lifecycle_id"], now["cycles"])
        return self.predictions.iloc[rows].set_axis(now["aircraft_id"].to_numpy())


class Retrained:
    """Learns every week from the engines that failed under the policy it works for.

    Failures are read from the fleet view, so it knows exactly what a planner would know. Engines
    that were swapped early are left out, see ml.train.with_fleet_failures.
    """

    def __init__(self, features: pd.DataFrame, training: pd.DataFrame, first: RulModel):
        self.lookup, self.features, self.training = Lookup(features), features, training
        self.model = first
        self.train = training[training["partition"] == "train"]
        self.calibration = training[training["partition"] == "calibration"].reset_index(drop=True)
        self.score = headline(compare(first, self.train, self.calibration))
        self.failures: dict[str, int] = {}
        self.learned = 0
        # One row per retraining: day, failed engines known, promoted
        self.log: list[dict] = []

    def __call__(self, view: FleetView) -> pd.DataFrame:
        failed = view.aircraft[view.aircraft["status"] == WAITING]
        self.failures |= dict(zip(failed["engine_lifecycle_id"], failed["cycles"], strict=True))
        # Without a new failure the data are the same, and so is the model.
        new = len(self.failures) > self.learned
        if view.day > 0 and view.day % RETRAIN_EVERY == 0 and new:
            self._retrain(view.day)
        now = _can_be_predicted(view)
        rows = self.lookup.rows(now["engine_lifecycle_id"], now["cycles"])
        return self.model.predict(self.features.iloc[rows]).set_axis(now["aircraft_id"].to_numpy())

    def _retrain(self, day: int) -> None:
        known = pd.DataFrame({"cycles": pd.Series(self.failures)}).rename_axis(KEY[0])
        known = known.reset_index().assign(failed=True, right_censored=False, known_date="1970")
        life = self.features["engine_lifecycle_id"]
        mine = self.features[life.isin(known[KEY[0]])]
        data = with_fleet_failures(self.training, mine, known, "1970")
        model = RulModel().fit(data.train).calibrate(data.calibration)
        score = headline(compare(model, self.train, self.calibration))
        verdict = judge(score, self.score)
        if verdict.promote:
            self.model, self.score = model, score
        self.learned = len(self.failures)
        self.log.append({"day": day, "failures": self.learned, "promoted": verdict.promote})


# --- Making and loading files ---------------------------------------------------------------------


def load_training() -> pd.DataFrame:
    return pd.read_parquet(TRAINING_TABLE)


def first_model(training: pd.DataFrame) -> RulModel:
    """The model as it was before day 1: no fleet failures yet. The same one NASA's test used."""
    part = {name: rows.reset_index(drop=True) for name, rows in training.groupby("partition")}
    return RulModel().fit(part["train"]).calibrate(part["calibration"])


def file_of(world: World) -> Path:
    """The fingerprint is in the name, so a file can never be used for a different world."""
    return FOLDER / f"{world.partition}_{world.seed}_{world.fingerprint()}.parquet"


def load_world(world: World) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Features and the frozen model's predictions of one world."""
    table = pd.read_parquet(file_of(world))
    estimates = ["point", "p10", "p50", "p90"]
    return table.drop(columns=estimates), table[estimates]


def seeds_of(text: str) -> list[int]:
    first, _, last = text.partition("-")
    return list(range(int(first), int(last or first) + 1))


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare predictions for simulated worlds")
    parser.add_argument("--partition", choices=["validation", "backtest"], required=True)
    parser.add_argument("--seeds", type=seeds_of, required=True, help="for example 401-410")
    args = parser.parse_args()
    inputs, config, levels = load_inputs(), load_config(), list(load_reference().levels)
    model = first_model(load_training())
    FOLDER.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        spark = local_spark(Path(work), "assetiq-predictions", cores=4, memory="4g")
        spark.sparkContext.setLogLevel("ERROR")
        for seed in args.seeds:
            world = world_of(inputs, config, args.partition, seed)
            if file_of(world).exists():
                print(f"{file_of(world).name} is already there", flush=True)
                continue
            features = world_features(spark, inputs, world, levels)
            predicted = model.predict(features)[["point", "p10", "p50", "p90"]]
            # A half-written file must never look finished.
            part = file_of(world).with_suffix(".part")
            pd.concat([features, predicted], axis=1).to_parquet(part, index=False)
            part.rename(file_of(world))
            print(f"{file_of(world).name}: {len(features):,} flights", flush=True)
        spark.stop()


if __name__ == "__main__":
    main()
