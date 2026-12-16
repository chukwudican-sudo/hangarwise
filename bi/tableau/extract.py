"""Tableau's own data files (.hyper), which Tableau Public requires: it refuses plain CSV.

Written with Tableau's free Hyper API. Each file holds one table, called "Extract" in the schema
"Extract": the layout Tableau has used for single-table extracts since before 2020, which every
current version still opens. The workbook says where the files are (`build._extract`).
"""

import datetime
from pathlib import Path

import pandas as pd
from tableauhyperapi import (
    Connection,
    CreateMode,
    HyperProcess,
    Inserter,
    Nullability,
    SqlType,
    TableDefinition,
    TableName,
    Telemetry,
)

TABLE = TableName("Extract", "Extract")
FOLDER = "Data/Extracts"
TYPES = {
    "string": SqlType.text,
    "integer": SqlType.big_int,
    "real": SqlType.double,
    "date": SqlType.date,
}
SETTINGS = {
    # File format 2: readable by every Tableau release since 2022.1.
    "default_database_version": "2",
    # No hyperd.log in the folder this runs from.
    "log_config": "",
}


def path(file: str) -> str:
    """Where the workbook finds the file, inside the packaged workbook."""
    return f"{FOLDER}/{file}.hyper"


def _value(value, kind: str):
    if pd.isna(value):
        return None
    if kind == "date":
        return datetime.date.fromisoformat(str(value)[:10])
    if kind == "integer":
        return int(value)
    if kind == "real":
        return float(value)
    return str(value)


def write(tables: dict[str, pd.DataFrame], columns: dict[str, dict[str, str]], folder: Path):
    """One .hyper file per table, with the columns and types the workbook declares."""
    written = {}
    # Hyper runs as a small server while the files are written. It sends Tableau nothing.
    with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU, parameters=SETTINGS) as hyper:
        for name, table in tables.items():
            kinds = columns[name]
            if list(table.columns) != list(kinds):
                raise ValueError(f"{name} has other columns than the workbook expects")
            target = folder / f"{name}.hyper"
            definition = TableDefinition(
                TABLE,
                [
                    TableDefinition.Column(column, TYPES[kind](), Nullability.NULLABLE)
                    for column, kind in kinds.items()
                ],
            )
            with Connection(hyper.endpoint, target, CreateMode.CREATE_AND_REPLACE) as connection:
                connection.catalog.create_schema(TABLE.schema_name)
                connection.catalog.create_table(definition)
                rows = (
                    [_value(value, kind) for value, kind in zip(row, kinds.values(), strict=True)]
                    for row in table.itertuples(index=False, name=None)
                )
                with Inserter(connection, definition) as inserter:
                    inserter.add_rows(rows)
                    inserter.execute()
            written[name] = target
    return written


def read(target: Path) -> pd.DataFrame:
    """The rows of a .hyper file, for the tests and for checking a package by hand."""
    with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU, parameters=SETTINGS) as hyper:
        with Connection(hyper.endpoint, target) as connection:
            columns = connection.catalog.get_table_definition(TABLE).columns
            names = [column.name.unescaped for column in columns]
            rows = connection.execute_list_query(f"SELECT * FROM {TABLE}")
    # Hyper returns its own date type. As text, both say the same: 2026-01-01.
    rows = [[v.to_date() if hasattr(v, "to_date") else v for v in row] for row in rows]
    return pd.DataFrame(rows, columns=names)
