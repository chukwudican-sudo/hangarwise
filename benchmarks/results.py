"""Where results are kept, and what is written down with them."""

import datetime as dt
import json
import platform
import subprocess
import tempfile
from pathlib import Path

from optimizer.compare import CODE, clean_commit
from simulator.source import REPO, SHA256

FOLDER = REPO / "docs" / "benchmarks"
# Not inside the project. If that folder is synced to a cloud drive, the sync program works on the
# same files as the benchmark: it slows everything down, and it once even broke a run.
WORK = Path(tempfile.gettempdir()) / "assetiq-benchmarks"


def _mac(name: str) -> str:
    return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()


def machine() -> str:
    """Enough to judge the numbers, and nothing that identifies the computer."""
    if platform.system() != "Darwin":
        return f"{platform.system()} {platform.machine()}"
    memory = int(_mac("hw.memsize")) // 1024**3
    return f"{_mac('machdep.cpu.brand_string')}, {_mac('hw.ncpu')} cores, {memory} GB memory"


def context(command: str) -> dict[str, str]:
    """Refuses uncommitted code, so that every result belongs to exact code."""
    return {
        "command": command,
        "commit": clean_commit((*CODE, "quality", "benchmarks")),
        "date": f"{dt.date.today()}",
        "machine": machine(),
        "data": f"NASA C-MAPSS, sha256 {SHA256[:16]}",
    }


def load(name: str) -> dict | None:
    path = FOLDER / f"{name}.json"
    return json.loads(path.read_text()) if path.exists() else None


def save(name: str, content: dict) -> Path:
    FOLDER.mkdir(parents=True, exist_ok=True)
    path = FOLDER / f"{name}.json"
    path.write_text(json.dumps(content, indent=2) + "\n")
    return path
