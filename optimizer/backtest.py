"""The comparison that counts: three policies, 20 simulated fleets of engines nobody has seen.

  python -m optimizer.backtest     writes docs/backtest-results.json and docs/backtest-report.md

Every policy faces the same 20 worlds. The settings come from config/policies.yaml, tuned on
validation fleets. The two policies that use predictions run twice: with the model retrained every
week, as in the real pipeline, and with the model frozen as it was before day 1.

The results file remembers the settings, the costs and the model. Running it again with anything
changed is refused, unless a reason is given, and then the reason goes into the report. Otherwise it
would be easy to keep changing things until the result looks good.
"""

import argparse
import hashlib
import json
import sys
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from ml.model import RulModel
from ml.official_test import CAP, fingerprint
from ml.official_test import RESULTS as OFFICIAL_TEST
from ml.training_data import OUTPUT as TRAINING_TABLE
from optimizer.compare import Difference, clean_commit, difference
from optimizer.costs import load_costs
from optimizer.predictions import first_model
from optimizer.risk import EARLY_FAILURES
from optimizer.runs import Run, execute_all
from optimizer.settings import load_settings
from simulator.config import load_config
from simulator.source import REPO

SEEDS = range(1001, 1021)
RESULTS = REPO / "docs" / "backtest-results.json"
REPORT = REPO / "docs" / "backtest-report.md"
# name in the report -> policy, retrain
VARIANTS = {
    "Fixed interval": ("fixed_interval", False),
    "Threshold rule": ("threshold", True),
    "Optimizer": ("optimizer", True),
    "Threshold rule, frozen model": ("threshold", False),
    "Optimizer, frozen model": ("optimizer", False),
}
MAIN = ["Fixed interval", "Threshold rule", "Optimizer"]


def assumptions() -> dict[str, str]:
    """Short hashes of everything that could change the result."""
    training = pd.read_parquet(TRAINING_TABLE)
    train = training[training["partition"] == "train"].reset_index(drop=True)
    # Made in the same way as for NASA's official test, so that the two can be compared.
    models = [first_model(training), RulModel(cap=CAP).fit(train)]

    def short(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    return {
        "settings": short(json.dumps(load_settings(), sort_keys=True)),
        "costs": short(json.dumps(asdict(load_costs()), sort_keys=True)),
        "risk_curve": short(EARLY_FAILURES.read_text()),
        "fleet": load_config().fingerprint(),
        "model": fingerprint(models, training),
    }


def check_unchanged(results: Path, now: dict[str, str], reason: str | None) -> list[str]:
    """Refuse a second try with other settings. Returns the reasons given so far."""
    if not results.exists():
        return []
    before = json.loads(results.read_text())
    changed = sorted(name for name in now if before["assumptions"].get(name) != now[name])
    if not changed:
        return before["reruns"]
    if not reason:
        raise PermissionError(
            f"The backtest was already run, and since then this changed: {', '.join(changed)}."
            ' If that is right, say why with --reason "...". It will be shown in the report.'
        )
    return [*before["reruns"], f"{', '.join(changed)}: {reason}"]


def run_backtest(seeds=SEEDS) -> pd.DataFrame:
    settings, costs = load_settings(), load_costs()
    return execute_all(
        [
            Run(
                "backtest",
                seed,
                policy,
                settings[policy],
                retrain=retrain,
                costs=costs,
                label={"variant": variant},
            )
            for seed in seeds
            for variant, (policy, retrain) in VARIANTS.items()
        ],
        # Fewer than usual, because retraining needs a lot of memory.
        processes=4,
    )


def words(gap: Difference, digits: int = 0, percent: bool = True) -> str:
    """For example: -8,300 (-9,100 to -7,500), -22%"""
    text = f"{gap.mean:,.{digits}f} ({gap.low:,.{digits}f} to {gap.high:,.{digits}f})"
    if not gap.is_clear:
        return f"{text}, not clear"
    return f"{text}, {gap.share:+.0%}" if percent and gap.reference else text


def write_report(table: pd.DataFrame, details: dict) -> None:
    costs, seeds = load_costs(), table["seed"].nunique()
    worth = table["life_at_end"] * costs.wasted_flight
    table = table.assign(cost_after=table["cost"] - worth)
    mean = table.groupby("variant").mean(numeric_only=True)
    spread = table.groupby("variant").std(numeric_only=True)

    def cell(variant: str, metric: str, style: str) -> str:
        return f"{mean.at[variant, metric]:{style}} ± {spread.at[variant, metric]:{style}}"

    lines = [
        "# Does the optimizer beat simpler maintenance rules?",
        "",
        "NASA C-MAPSS simulated engine data, made-up costs. These are simulated outcomes under the"
        " assumptions in `config/costs.yaml` and `config/simulation.yaml`, not real savings."
        " Generated by `python -m optimizer.backtest`. Don't edit it by hand.",
        "",
        f"{seeds} simulated fleets of 240 aircraft, 90 days each, built from NASA engines that"
        " neither the model nor the tuning has seen. In every fleet, all policies face the same"
        " engines, flights and failure points.",
        "",
        "## Results",
        "",
        "Average per fleet ± how much it varies between fleets (one standard deviation).",
        "",
        "| Policy | Failures | Days on the ground | Wasted flights | Planned swaps | Available |"
        " Cost |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for variant in VARIANTS:
        lines.append(
            f"| {variant} | {cell(variant, 'failures', '.1f')} |"
            f" {cell(variant, 'downtime', ',.0f')} | {cell(variant, 'wasted_life', ',.0f')} |"
            f" {cell(variant, 'swaps', '.0f')} | {cell(variant, 'availability', '.1%')} |"
            f" {cell(variant, 'cost', ',.0f')} |"
        )
    lines += [
        "",
        "## Differences",
        "",
        "The difference within each fleet first, then the average over the fleets, with a 95%"
        ' interval. "Not clear" means the interval includes zero, so it could be luck.',
        "",
        "| Metric | Optimizer vs fixed interval | Threshold rule vs fixed interval |"
        " Optimizer vs threshold rule |",
        "| --- | --- | --- | --- |",
    ]
    pairs = [(MAIN[2], MAIN[0]), (MAIN[1], MAIN[0]), (MAIN[2], MAIN[1])]
    for title, metric, digits in (
        ("Failures", "failures", 1),
        ("Days on the ground", "downtime", 0),
        ("Wasted flights", "wasted_life", 0),
        ("Planned swaps", "swaps", 0),
        ("Cost", "cost", 0),
    ):
        cells = [words(difference(table, metric, *pair), digits) for pair in pairs]
        lines.append(f"| {title} | {' | '.join(cells)} |")
    after = [words(difference(table, "cost_after", *pair), percent=False) for pair in pairs]
    lines += [
        "",
        "**Is the saving only postponed?** A policy could look cheap by leaving worn engines for"
        " the next quarter. So here is the cost difference again, after giving every policy credit"
        f" for the flights still left in its engines on the last day ({costs.wasted_flight} per"
        " flight, the same price as a wasted one):",
        "",
        f"- Optimizer vs fixed interval: {after[0]}",
        f"- Threshold rule vs fixed interval: {after[1]}",
        f"- Optimizer vs threshold rule: {after[2]}",
        "",
        "## Does weekly retraining help?",
        "",
        "The same policies with the model retrained every week, against the model frozen before"
        " day 1. A retrained model is only used if it is better on validation fleets.",
        "",
        "| Policy | Failures | Cost | Retrained | Better and used |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name in MAIN[1:]:
        frozen = f"{name}, frozen model"
        lines.append(
            f"| {name} | {words(difference(table, 'failures', name, frozen), 1, False)} |"
            f" {words(difference(table, 'cost', name, frozen), 0, False)} |"
            f" {mean.at[name, 'retrained']:.1f} times per fleet |"
            f" {mean.at[name, 'promoted']:.1f} times per fleet |"
        )
    tested = json.loads(OFFICIAL_TEST.read_text())["fingerprint"]
    same_model = details["assumptions"]["model"] == tested
    plans = table[table["variant"].str.startswith("Optimizer")]
    total = int(plans["plans"].sum())
    other = plans[["not_proved_best", "fallback_days", "infeasible_days"]].sum().sum()
    proved = total - int(other)
    lines += [
        "",
        "## Did the planner always deliver?",
        "",
        f"{total:,} plans, one per airport per day. {proved:,} of them are proved to be the best"
        f" possible. {int(plans['not_proved_best'].sum()):,} are valid, but might not be the best."
        f" A fallback plan was used {int(plans['fallback_days'].sum()):,} times, and"
        f" {int(plans['infeasible_days'].sum()):,} times there was no valid plan and an alert was"
        f" given instead. Solving took {1000 * plans['mean_seconds'].mean():.0f} milliseconds on"
        f" average and {1000 * plans['worst_seconds'].max():.0f} at most.",
        "",
        "## What this doesn't show",
        "",
        "- The intervals cover the luck of the simulated fleets. The fleets share 142 NASA engines,"
        " so they say nothing about other kinds of engines.",
        "- Sensor data are clean here. How well bad data are caught is in"
        " `docs/data-quality-report.md`.",
        "- A failure only costs money and time in this simulation. Safety isn't modelled.",
        "",
        "## Where it comes from",
        "",
        f"Commit `{details['commit']}`. The model before day 1 is"
        + (" " if same_model else " **not** ")
        + "the one that took NASA's official test, see `docs/official-test-report.md`. Settings"
        " from `config/policies.yaml`:",
        "",
        *[f"- {policy}: `{values}`" for policy, values in load_settings().items()],
        "",
        "Fingerprints: " + ", ".join(f"{k} `{v}`" for k, v in details["assumptions"].items()) + ".",
        "",
    ]
    if details["reruns"]:
        lines += ["Run again after a change:", ""]
        lines += [f"- {reason}" for reason in details["reruns"]] + [""]
    REPORT.write_text("\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare the three policies")
    parser.add_argument("--reason", help="why it is run again after something changed")
    args = parser.parse_args()
    now = assumptions()
    try:
        reruns = check_unchanged(RESULTS, now, args.reason)
    except PermissionError as error:
        print(error)
        return 1
    details = {"commit": clean_commit(), "assumptions": now, "reruns": reruns}
    table = run_backtest()
    # How long a run took differs every time, and isn't part of the result.
    rows = json.loads(table.to_json(orient="records", double_precision=6))
    RESULTS.write_text(json.dumps({**details, "runs": rows}, indent=1) + "\n")
    write_report(table, details)
    print(REPORT.read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
