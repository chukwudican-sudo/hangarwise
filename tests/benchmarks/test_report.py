"""The text of the report has to follow from the numbers, whichever way they come out."""

import itertools

import numpy as np
import pytest

from benchmarks import report
from benchmarks.planner import together
from benchmarks.results import FOLDER, load
from benchmarks.spark_vs_pandas import REPEATS, waiting
from optimizer.check import violations
from optimizer.plan import make_plan
from optimizer.problem import Problem, Status, cost_of


def runs(times: dict[tuple[int, str], list[float] | str]) -> list[dict]:
    rows = []
    for (size, engine), found in times.items():
        for number, value in enumerate([found] if isinstance(found, str) else found, start=1):
            ok = not isinstance(value, str)
            rows.append(
                {
                    "engine": engine,
                    "engines": size,
                    "repeat": number,
                    "outcome": "ok" if ok else value,
                    "seconds": value if ok else 99.0,
                    "peak_gb": number,
                    "steps": {"readings": 1.0, "flags": 1.0, "features": 1.0} if ok else {},
                }
            )
    return rows


def test_the_middle_run_counts_and_the_highest_memory():
    found = report.middle(runs({(100, "pandas"): [9.0, 2.0, 3.0]}), 100, "pandas")
    assert found == {"seconds": 3.0, "low": 2.0, "high": 9.0, "peak_gb": 3, "runs": 3}


@pytest.mark.parametrize(
    ("big", "expected"),
    [
        ({"pandas": [1.0], "spark": [5.0]}, "pandas was faster at every size measured, up to 900"),
        ({"pandas": [9.0], "spark": [5.0]}, "pandas was faster at 100 engines, Spark at 900."),
        ({"pandas": "over_memory", "spark": [5.0]}, "At 900 engines, pandas didn't finish"),
    ],
)
def test_the_verdict_follows_the_numbers(big, expected):
    small = {(100, "pandas"): [1.0], (100, "spark"): [5.0]}
    table = runs(small | {(900, engine): found for engine, found in big.items()})
    assert expected in report.verdict(table, [100, 900])


def test_spark_can_win_everywhere_too():
    table = runs({(100, "pandas"): [5.0], (100, "spark"): [1.0]})
    assert report.verdict(table, [100]) == "Spark was faster at every size measured."


def test_an_interrupted_benchmark_goes_on_where_it_stopped():
    everything = waiting([], [100, 900])
    assert len(everything) == 2 * 2 * REPEATS and everything[0] == (100, 1, "pandas")
    done = runs({(100, "pandas"): [1.0], (100, "spark"): [1.0], (900, "pandas"): "over_memory"})
    rest = waiting(done, [100, 900])
    assert rest[0] == (100, 2, "pandas")
    # Giving up once is enough. Trying again would only cost time.
    assert not [r for r in rest if r[0] == 900 and r[2] == "pandas"]
    assert len([r for r in rest if r[0] == 900 and r[2] == "spark"]) == REPEATS


def problem(seed: int, horizon: int = 6) -> Problem:
    rng = np.random.default_rng(seed)
    return Problem(
        horizon=horizon,
        swap_days=2,
        shop_days=3,
        aircraft=tuple("abcde"),
        start_cost=rng.uniform(0, 10, (5, horizon)),
        skip_cost=rng.uniform(5, 15, 5),
        free_jobs=rng.integers(1, 3, horizon + 1),
        spares=rng.integers(1, 3, horizon),
        may_ground=np.full(horizon + 1, 3),
    )


def test_bases_put_together_keep_all_their_aircraft_and_limits():
    parts = [problem(seed) for seed in range(4)]
    big = together(parts)
    assert len(set(big.aircraft)) == 20
    assert big.start_cost.shape == (20, 6) and big.skip_cost.shape == (20,)
    for name in ("free_jobs", "spares", "may_ground"):
        np.testing.assert_array_equal(
            getattr(big, name), np.sum([getattr(p, name) for p in parts], axis=0)
        )
    plans = [make_plan(p) for p in parts]
    plan = make_plan(big)
    assert plan.status is Status.OPTIMAL and not violations(big, plan.starts)
    # Sharing crews and spares can only help, never hurt.
    apart = sum(cost_of(p, found.starts) for p, found in zip(parts, plans, strict=True))
    assert cost_of(big, plan.starts) <= apart + 0.1


def test_bases_with_other_rules_are_not_mixed():
    with pytest.raises(ValueError, match="same horizon"):
        together([problem(1), problem(2, horizon=7)])


def test_the_report_in_the_repo_is_up_to_date():
    if not any(load(name) for name in report.SECTIONS):
        pytest.skip("nothing measured yet")
    assert report.REPORT.read_text() == report.build()
    for name in itertools.chain(report.SECTIONS):
        if results := load(name):
            assert results["context"]["commit"] in report.REPORT.read_text()
    assert FOLDER.exists()


def test_the_speed_section_reports_the_stopped_days_apart():
    spread = {"median": 120.0, "min": 100.0, "max": 200.0}
    results = {
        "context": {"command": "c", "date": "d", "commit": "abc", "machine": "m", "data": "x"},
        "summary": {
            "days": 3, "days_stopped_by_the_gate": 1, "landing_to_gold_s": spread,
            "job_s": spread, "setup_s": spread, "execution_s": spread,
            "flights": {"median": 450, "min": 400, "max": 500},
            "flights_per_second_of_work": 4.25,
        },
        "days": [{"waited_for_correction_s": 0, "landing_to_gold_s": 120.0}] * 2
        + [{"waited_for_correction_s": 900.0, "landing_to_gold_s": 240.0}],
    }  # fmt: skip
    text = "\n".join(report.speed_section(results))
    assert "| Landing files to gold | 2.0 min | 100.0 s | 3.3 min |" in text
    assert "4.2 flights per second" in text
    assert "The 1 day the quality gate stopped is left out" in text and "waited 15.0 min" in text
    assert "then took 4.0 min" in text


def test_the_clustering_section_compares_the_data_read():
    def measured(files, engine_bytes, day_bytes):
        def query(read):
            run = {"read_bytes": read, "rows_read": 10, "total_ms": 500}
            return {"runs": [run, run], "middle_ms": 500}

        asked = {"one engine": query(engine_bytes), "one day": query(day_bytes)}
        return {"layout": {"files": files, "bytes": 2_000_000}, "queries": asked}

    results = {
        "context": {"command": "c", "date": "d", "commit": "abc", "machine": "m", "data": "x"},
        "gold": measured(1, 800_000, 600_000), "copies": 50, "rows": 3_000_000,
        "before": measured(93, 39_000_000, 300_000), "after": measured(6, 6_500_000, 5_200_000),
    }  # fmt: skip
    text = "\n".join(report.clustering_section(results))
    assert "| One engine | 50 copies, as appended | 93 | 39.0 MB | 10 | 0.500 s |" in text
    assert "- One engine: 39.0 MB read as appended, 6.5 MB after OPTIMIZE: 6 times less." in text
    assert "- One day: 0.3 MB read as appended, 5.2 MB after OPTIMIZE: 17 times more." in text
    assert "1 file of 2 MB" in text and "Each query ran 2 times" in text
    assert "The slowest of all 12 queries took 0.500 s." in text
