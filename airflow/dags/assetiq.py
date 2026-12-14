"""Shared by all DAGs: settings, logins and the logbook. This file defines no DAG."""

import datetime as dt
import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from airflow.sdk import Asset

# New files have landed. Downstream DAGs start on this signal, not on a guessed time.
LANDING = Asset("assetiq://landing/files")

DEFAULT_ARGS = {
    "retries": 2,
    "retry_delay": timedelta(seconds=30),
    "retry_exponential_backoff": True,
    "execution_timeout": timedelta(minutes=45),
    # Free Edition runs at most 5 tasks at once. The pool has 5 slots.
    "pool": "databricks",
}


@dataclass(frozen=True)
class Settings:
    run: str
    start: dt.date
    days: int
    prefix: str

    @property
    def folder(self) -> Path:
        """Where the simulator wrote this run, as seen from inside the container."""
        return Path("/opt/assetiq/data/sim") / self.run

    @property
    def landing(self) -> str:
        return f"/Volumes/assetiq/{self.prefix}landing/files/{self.run}"


def settings() -> Settings:
    return Settings(
        run=os.environ["ASSETIQ_RUN"],
        start=dt.date.fromisoformat(os.environ["ASSETIQ_START"]),
        days=int(os.environ["ASSETIQ_DAYS"]),
        prefix=os.environ["ASSETIQ_PREFIX"],
    )


# The imports below are inside the functions on purpose. Airflow reads every DAG file again and
# again, and loading the Databricks client each time would slow it down.


def login(name: str):
    """A limited Databricks login: "simulator" may only drop files, "pipeline" runs the pipeline."""
    from pipelines.workspace import identity_client

    return identity_client(dict(os.environ), name)


def logbook():
    from pipelines.clock import Logbook

    client, config = login("pipeline"), settings()
    warehouse = next(iter(client.warehouses.list())).id
    book = Logbook(client, warehouse, config.prefix, config.run)
    book.create()
    return book


def next_step():
    from pipelines.clock import next_step as decide

    config = settings()
    return decide(logbook().entries(), config.start, config.days)
