"""Small helpers for moving tables between Spark and pandas."""

import pandas as pd
from pyspark.sql import DataFrame


def to_pandas(table: DataFrame) -> pd.DataFrame:
    """Like toPandas(), without the query statistics that Databricks attaches to the result.

    pandas copies those statistics on every small step after that. One evening of planning took
    three minutes instead of seconds because of it.
    """
    result = table.toPandas()
    result.attrs = {}
    return result
