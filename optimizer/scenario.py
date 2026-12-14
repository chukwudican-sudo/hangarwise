"""The what-if settings behind the dashboard's slicers."""

import itertools
from dataclasses import dataclass

import pandas as pd

from simulator.config import SimulationConfig

CREWS = (1, 2, 3, 4, 5)
SHOP_DAYS = (5, 10, 20)


@dataclass(frozen=True)
class Scenario:
    crews: int
    shop_days: int

    @property
    def key(self) -> str:
        return f"c{self.crews}-s{self.shop_days}"

    @property
    def changes(self) -> dict:
        return {"crews": self.crews, "shop_days": self.shop_days}


def scenarios() -> list[Scenario]:
    return [Scenario(*pair) for pair in itertools.product(CREWS, SHOP_DAYS)]


def scenario_table(config: SimulationConfig) -> pd.DataFrame:
    """gold.dim_scenario"""
    usual = Scenario(config.crews_per_base, config.shop_days)
    return pd.DataFrame(
        {
            "scenario_key": [s.key for s in scenarios()],
            "crews_per_base": [s.crews for s in scenarios()],
            "shop_days": [s.shop_days for s in scenarios()],
            "is_default": [s == usual for s in scenarios()],
        }
    )
