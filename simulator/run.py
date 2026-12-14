"""Simulate the fleet and write everything to data/sim/<name>/.

  python -m simulator.run                                  the standard run on the backtest engines
  python -m simulator.run --partition validation           the fleet used for tuning
  python -m simulator.run --seed 2 --interval 150 --clean  another world, without any problems

Folders in the output:
  landing/      what the platform receives
  labels/       what may be learned from
  eval_truth/   the answers, for the backtest and the final evaluation only
  corrections/  right values for the problems that stop the pipeline
"""

import argparse
import shutil
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from simulator import labels, landing
from simulator.config import SimulationConfig, load_config
from simulator.faults import Delivery, FaultInjector, load_faults
from simulator.fleet import FleetResult, history
from simulator.partitions import load_partitions, only
from simulator.policies import Policy, fixed_interval, simulate
from simulator.profile import RUNS_FILE, STATS_FILE
from simulator.readings import ReadingMaker
from simulator.source import REPO, SHA256, download, load_official_test_rul, load_train
from simulator.world import World, build_world

OUTPUT = REPO / "data" / "sim"
DEFAULT_INTERVAL = 150


@dataclass(frozen=True)
class Inputs:
    """Everything the simulator reads from disk, so tests can hand in small made-up data instead."""

    engines: pd.DataFrame
    partitions: pd.DataFrame
    stats: pd.DataFrame
    runs: pd.DataFrame
    official_test_rul: pd.DataFrame


def load_inputs() -> Inputs:
    download()
    return Inputs(
        engines=load_train(),
        partitions=load_partitions(),
        stats=pd.read_csv(STATS_FILE),
        runs=pd.read_csv(RUNS_FILE),
        official_test_rul=load_official_test_rul(),
    )


@dataclass
class Simulation:
    world: World
    fleet: FleetResult
    history: pd.DataFrame
    clean: pd.DataFrame
    delivery: Delivery


def run_simulation(
    inputs: Inputs,
    config: SimulationConfig,
    seed: int,
    partition: str,
    policy: Policy,
    fault_settings: dict[str, dict],
) -> Simulation:
    engines = only(inputs.engines, partition, inputs.partitions)
    lives = engines.groupby(["subset", "unit"])["cycle"].max().rename("life").reset_index()
    world = build_world(config, seed, partition, lives)
    fleet = simulate(world, policy)
    maker = ReadingMaker(world, engines, inputs.stats)
    clean = maker.make(fleet.flown)
    injector = FaultInjector(world, clean, fleet.asset_events, inputs.runs, fault_settings)
    return Simulation(world, fleet, maker.make(history(world)), clean, injector.run())


def _clear(folder: Path) -> None:
    """Remove the output of an older run, and refuse to touch any folder that isn't one."""
    if folder.exists() and any(folder.iterdir()):
        if not (folder / "manifest.json").is_file():
            raise RuntimeError(f"{folder} isn't a simulation folder, so it won't be replaced")
        shutil.rmtree(folder)


def write_simulation(
    folder: Path, inputs: Inputs, simulation: Simulation, details: dict
) -> dict[str, int]:
    """Write all files of one run. An older run in the same folder is replaced."""
    world, fleet, delivery = simulation.world, simulation.fleet, simulation.delivery
    config = world.config
    _clear(folder)
    land, label, truth = folder / "landing", folder / "labels", folder / "eval_truth"
    for part in (land, label, truth):
        part.mkdir(parents=True)

    files = landing.write_readings(land, delivery.rows)
    base = simulation.history["aircraft_id"].map(world.aircraft.set_index("aircraft_id")["base"])
    landing.write_history(land, simulation.history, base)
    for kind in ("asset_events", "maintenance_events"):
        events = getattr(fleet, kind)
        events.attrs["start_date"] = config.start_date
        landing.write_daily(land, kind, events)
    landing.write_corrections(folder / "corrections", delivery.corrections)

    observed = labels.observed_failures(world, fleet.maintenance_events)
    tables = {
        label / "training_labels": labels.training_labels(
            config, inputs.engines, inputs.partitions
        ),
        label / "training_readings": labels.training_readings(
            config, inputs.engines, inputs.partitions
        ),
        label / "observed_failures": observed,
        truth / "lifecycle_truth": labels.lifecycle_truth(world),
        truth / "official_test_rul": inputs.official_test_rul,
        truth / "fault_log": delivery.log,
    }
    for path, table in tables.items():
        path.with_suffix(".parquet").write_bytes(landing.to_parquet(table))

    events = fleet.maintenance_events
    started = events["event_type"] == "swap_started"
    counts = {
        "reading_files": files,
        "readings_flown": len(simulation.clean),
        "readings_delivered": len(delivery.rows),
        "history_readings": len(simulation.history),
        "failures": int((events["event_type"] == "failure").sum()),
        "planned_swaps": int((started & (events["reason"] == "planned")).sum()),
        "problems": int(delivery.log["fault_id"].nunique()),
        "problem_readings": len(delivery.log),
    }
    landing.write_manifest(
        folder,
        {
            "label": "Synthetic augmentation of NASA C-MAPSS. Simulated, not real engines.",
            **details,
            "seed": world.seed,
            "partition": world.partition,
            "config": config.fingerprint(),
            "source_sha256": SHA256,
            "world": world.fingerprint(),
            "counts": counts,
        },
    )
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate the fleet")
    parser.add_argument("--partition", choices=["validation", "backtest"], default="backtest")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument(
        "--interval",
        type=int,
        default=DEFAULT_INTERVAL,
        help="swap engines after this many flights",
    )
    parser.add_argument("--clean", action="store_true", help="don't add any problems")
    parser.add_argument("--name", help="folder name, made up from the options if left out")
    args = parser.parse_args()
    if args.name and not args.name.replace("_", "").replace("-", "").isalnum():
        parser.error("--name may only hold letters, digits, - and _")

    inputs, config = load_inputs(), load_config()
    simulation = run_simulation(
        inputs,
        config,
        args.seed,
        args.partition,
        fixed_interval(args.interval),
        {} if args.clean else load_faults(),
    )
    name = args.name or f"{args.partition}_seed{args.seed}" + ("_clean" if args.clean else "")
    details = {"policy": f"fixed interval, {args.interval} flights", "clean": args.clean}
    counts = write_simulation(OUTPUT / name, inputs, simulation, details)
    print(f"wrote {(OUTPUT / name).relative_to(REPO)}")
    for key, value in counts.items():
        print(f"  {key:20} {value:>8,}")


if __name__ == "__main__":
    main()
