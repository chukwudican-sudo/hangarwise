"""The three files behind the Tableau workbook, made from the exported gold tables.

Tableau Public can't connect to Databricks, so the workbook carries its own data. Every sheet reads
one flat file. That keeps the workbook free of joins, and anyone can download and check the rows.

  fleet_days    one row per aircraft and simulated day
  policies      one row per scenario, policy and simulated fleet
  policy_days   one row per scenario, policy and simulated day, for the fleet in the replay
"""

from pathlib import Path

import pandas as pd

from bi.export import FOLDER

NOT_FLYING = "not flying"


def fleet_days(days, health, dates, bases) -> pd.DataFrame:
    """What the first page shows. The same numbers as the Power BI page, aircraft by aircraft."""
    key = ["aircraft_id", "date_key"]
    health = health[[*key, "health_band", "days_p10", "due_30_days"]]
    table = days.merge(health, on=key, how="left", validate="one_to_one")
    table = table.merge(dates[["date_key", "date", "simulated_day"]], on="date_key")
    table = table.merge(bases[["base_key", "city", "latitude", "longitude"]], on="base_key")
    if len(table) != len(days):
        raise ValueError(f"{len(days) - len(table)} rows have an unknown day or base")
    # No prediction that evening means there was no flying engine: waiting for or in the hangar.
    flying = table["health_band"].notna()
    return pd.DataFrame(
        {
            "date": pd.to_datetime(table["date"]).dt.strftime("%Y-%m-%d"),
            "simulated_day": table["simulated_day"],
            "city": table["city"],
            "latitude": table["latitude"],
            "longitude": table["longitude"],
            "aircraft": table["aircraft_id"],
            "health": table["health_band"].fillna(NOT_FLYING),
            "days_left_cautious": table["days_p10"].round(1),
            "flying": flying.astype(int),
            "act_now": (table["health_band"] == "act now").astype(int),
            "due_30_days": table["due_30_days"].fillna(False).astype(int),
            "can_fly": (table["status"] == "available").astype(int),
        }
    ).sort_values(["simulated_day", "aircraft"], ignore_index=True)


def policies(results, scenarios) -> pd.DataFrame:
    table = results.merge(scenarios, on="scenario_key", validate="many_to_one")
    return pd.DataFrame(
        {
            "crews_per_base": table["crews_per_base"],
            "shop_days": table["shop_days"],
            "policy": table["policy"],
            "fleet": table["seed"],
            "failures": table["failures"],
            "cost": table["cost"],
            "wasted_flights": table["wasted_life"],
            "availability": table["availability"],
        }
    ).sort_values(["crews_per_base", "shop_days", "policy", "fleet"], ignore_index=True)


def policy_days(by_day, scenarios, dates) -> pd.DataFrame:
    """Costs are added up here and not in Tableau, so that no filter can change the running sum."""
    key = ["scenario_key", "policy", "date_key"]
    table = by_day.groupby(key, as_index=False)[["cost", "failures"]].sum().sort_values(key)
    so_far = table.groupby(key[:2])[["cost", "failures"]].cumsum()
    table = table.assign(cost_so_far=so_far["cost"].round(2), failures_so_far=so_far["failures"])
    table = table.merge(scenarios, on="scenario_key", validate="many_to_one")
    table = table.merge(dates[["date_key", "simulated_day"]], on="date_key")
    columns = ["crews_per_base", "shop_days", "policy", "simulated_day"]
    return table[[*columns, "cost_so_far", "failures_so_far"]].sort_values(
        columns, ignore_index=True
    )


def load(folder: Path = FOLDER) -> dict[str, pd.DataFrame]:
    def read(name: str) -> pd.DataFrame:
        return pd.read_parquet(folder / f"{name}.parquet")

    dates, scenarios = read("dim_date"), read("dim_scenario")
    health = read("bi_engine_health")
    return {
        "fleet_days": fleet_days(read("fact_aircraft_day"), health, dates, read("dim_base")),
        "policies": policies(read("fact_policy_result"), scenarios),
        "policy_days": policy_days(read("fact_policy_day"), scenarios, dates),
    }
