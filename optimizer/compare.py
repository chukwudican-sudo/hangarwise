"""Fair comparisons between policies: the same fleet under both, and how sure we can be.

Two policies in the same simulated world have the same engines, flights and failure points. So we
look at the difference per world first, and only then at the average. Comparing two averages would
mix the policies' effect with the luck of each fleet.
"""

import subprocess
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy import stats

from simulator.source import REPO

LEVEL = 0.95
# Everything that can change a result
CODE = ("optimizer", "simulator", "ml", "pipelines", "config")


def clean_commit(code: tuple[str, ...] = CODE) -> str:
    """The commit a result comes from. Refuses if the code was changed since."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=REPO, capture_output=True, text=True, check=True
        ).stdout.strip()

    if changed := git("status", "--porcelain", "--", *code):
        raise RuntimeError(f"Commit first, so the result belongs to exact code:\n{changed}")
    return git("rev-parse", "--short", "HEAD")


@dataclass(frozen=True)
class Difference:
    """first minus second, over the worlds they share."""

    mean: float
    low: float
    high: float
    worlds: int
    # Average of the second policy, to express the difference as a share
    reference: float

    @property
    def is_clear(self) -> bool:
        """The whole interval lies on one side of zero."""
        return self.low > 0 or self.high < 0

    @property
    def share(self) -> float:
        return self.mean / self.reference if self.reference else float("nan")


def difference(table: pd.DataFrame, metric: str, first: str, second: str) -> Difference:
    """table: one row per variant and seed. first and second: values in the column "variant"."""
    wide = table.pivot(index="seed", columns="variant", values=metric)[[first, second]]
    if wide.isna().any().any() or len(wide) < 2:
        raise ValueError(f"{first} and {second} weren't run on the same worlds")
    gaps = (wide[first] - wide[second]).to_numpy(dtype=float)
    # Student's t: the usual interval for an average of a small number of independent results.
    reach = stats.t.ppf((1 + LEVEL) / 2, len(gaps) - 1) * gaps.std(ddof=1) / np.sqrt(len(gaps))
    mean = gaps.mean()
    return Difference(mean, mean - reach, mean + reach, len(gaps), float(wide[second].mean()))
