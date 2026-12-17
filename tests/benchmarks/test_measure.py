"""The stopwatch and the memory meter have to be right before anything is compared with them."""

import sys
import time

import pytest

from benchmarks.measure import GB, family, measure

MB = 1024**2


def run(code: str, budget: int = 4 * GB, limit: float = 60):
    return measure([sys.executable, "-c", code], budget, limit)


def test_time_and_steps_are_reported():
    result = run("import time, json; time.sleep(1); print('noise'); print(json.dumps({'a': 1.5}))")
    assert result.outcome == "ok"
    assert result.steps == {"a": 1.5}
    assert 1 <= result.seconds < 10


def test_memory_is_what_the_program_really_took():
    hold = "import time; x = bytearray({}); time.sleep(1.5); print('{{}}')"
    small, big = run(hold.format(1)), run(hold.format(300 * MB).replace("bytearray(", "b'x' * ("))
    assert 290 * MB < big.peak_bytes - small.peak_bytes < 330 * MB


def test_memory_of_a_child_counts_too():
    """Spark does its work in a second program."""
    child = "import time; x = b'x' * (300 * 1024**2); time.sleep(1.5)"
    result = run(
        f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}]); print('{{}}')"
    )
    assert result.peak_bytes > 300 * MB


def test_a_program_over_its_budget_is_stopped_with_everything_it_started():
    child = "import time; x = b'x' * (400 * 1024**2); time.sleep(60)"
    seen = []

    def used(pid: int) -> int:
        from benchmarks.measure import memory_of

        seen[:] = family(pid)
        return sum(map(memory_of, seen))

    began = time.perf_counter()
    command = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    result = measure([sys.executable, "-c", command], 200 * MB, 60, used=used)
    assert result.outcome == "over_memory" and result.steps == {}
    assert time.perf_counter() - began < 30
    assert len(seen) == 2
    time.sleep(0.5)
    assert not set(seen) & set(family(1)), "something is still running"


def test_a_program_over_its_time_is_stopped():
    result = run("import time; time.sleep(60)", limit=1)
    assert result.outcome == "over_time"
    assert result.seconds < 5


@pytest.mark.parametrize("code", ["raise SystemExit(3)", "import os; os._exit(3)"])
def test_a_crash_is_not_a_result(code):
    result = run(code)
    assert (result.outcome, result.steps, result.details) == ("failed", {}, "exit code 3")


def test_a_crash_says_why():
    result = run("raise ValueError('the reason')")
    assert result.outcome == "failed"
    assert result.details.endswith("ValueError: the reason")
