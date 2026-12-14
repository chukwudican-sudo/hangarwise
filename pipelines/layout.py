"""Where everything lives. The same jobs run on Databricks and locally, only the layout differs."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Layout:
    # "assetiq" on Databricks. None locally, where Spark has no Unity Catalog.
    catalog: str | None
    # "dev_" or "", the same prefix as in bundle/databricks.yml
    prefix: str
    # Folder with readings/, history/, asset_events/, maintenance_events/ and corrections/
    landing: str
    # Folder where streams remember which files they have loaded
    checkpoints: str

    @property
    def on_databricks(self) -> bool:
        return self.catalog is not None

    def schema(self, layer: str) -> str:
        name = f"{self.prefix}{layer}"
        return f"{self.catalog}.{name}" if self.catalog else name

    def table(self, layer: str, name: str) -> str:
        return f"{self.schema(layer)}.{name}"


def databricks_layout(target: str, run: str) -> Layout:
    """target: dev or prod. run: the simulated run in the landing volume, e.g. backtest_seed1."""
    prefix = "dev_" if target == "dev" else ""
    return Layout(
        catalog="assetiq",
        prefix=prefix,
        landing=f"/Volumes/assetiq/{prefix}landing/files/{run}",
        checkpoints=f"/Volumes/assetiq/{prefix}bronze/checkpoints/{run}",
    )
