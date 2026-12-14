"""Run one program in a fresh process, and measure its time and its memory.

A fresh process every time, because a second run in the same process is faster than a real one, and
because memory that was used once is often not given back.

Spark is two programs: Python, and the Java machine that does the work. So memory is always counted
for the program and everything it started.
"""

import ctypes
import json
import os
import platform
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

GB = 1024**3
PAUSE_S = 0.2


@dataclass(frozen=True)
class Measurement:
    """outcome: ok, over_memory, over_time or failed. steps: seconds per step, if it finished."""

    outcome: str
    seconds: float
    peak_bytes: int
    steps: dict[str, float]
    details: str = ""


def _memory_on_mac(pid: int) -> int:
    """The "Memory" that Activity Monitor shows. It includes memory that macOS has compressed.

    The usual number (resident memory) goes down when the Mac is full and starts swapping, so a
    program would look smaller exactly when it is too big.
    """
    # Layout of rusage_info_v4 in macOS: a 16-byte id, then whole numbers. The eighth is the
    # "physical footprint".
    buffer = (ctypes.c_uint64 * 64)()
    failed = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage(pid, 4, ctypes.byref(buffer))
    return 0 if failed else int(buffer[2 + 7])


def _memory_on_linux(pid: int) -> int:
    try:
        lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    except OSError:
        return 0
    used = [int(line.split()[1]) for line in lines if line.startswith(("VmRSS", "VmSwap"))]
    return sum(used) * 1024


def memory_of(pid: int) -> int:
    """Bytes in use by one process, or 0 if it is gone."""
    return _memory_on_mac(pid) if platform.system() == "Darwin" else _memory_on_linux(pid)


def family(pid: int) -> list[int]:
    """A process and everything it started."""
    table = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=True)
    children: dict[int, list[int]] = {}
    for line in table.stdout.splitlines():
        child, parent = map(int, line.split())
        children.setdefault(parent, []).append(child)
    found, waiting = [], [pid]
    while waiting:
        found.append(waiting.pop())
        waiting.extend(children.get(found[-1], []))
    return found


def measure(
    command: list[str],
    budget_bytes: int,
    limit_s: float,
    cwd: Path | None = None,
    used: Callable[[int], int] = lambda pid: sum(map(memory_of, family(pid))),
) -> Measurement:
    """Run a command that prints its steps as JSON on its last line.

    It is stopped when it needs more memory than the budget, or more time than the limit.
    """
    began = time.perf_counter()
    # A file and not a pipe: Spark writes a lot, and a full pipe would make it wait for us.
    errors = tempfile.TemporaryFile("w+", errors="replace")
    # Its own group, so that stopping it also stops everything it started.
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=errors,
        text=True,
        start_new_session=True,
    )
    peak, outcome = 0, "ok"
    try:
        while process.poll() is None:
            peak = max(peak, used(process.pid))
            if peak > budget_bytes:
                outcome = "over_memory"
            elif time.perf_counter() - began > limit_s:
                outcome = "over_time"
            if outcome != "ok":
                break
            time.sleep(PAUSE_S)
    finally:
        seconds = time.perf_counter() - began
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        output = process.communicate()[0]
    if outcome == "ok" and process.returncode != 0:
        outcome = "failed"
    lines = output.strip().splitlines()
    steps = json.loads(lines[-1]) if outcome == "ok" else {}
    details = ""
    if outcome == "failed":
        errors.seek(0)
        details = f"exit code {process.returncode}\n{errors.read()[-3000:]}".strip()
    errors.close()
    return Measurement(outcome, seconds, peak, steps, details)
