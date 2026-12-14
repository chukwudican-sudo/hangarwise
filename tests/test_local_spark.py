"""Proves the local fallback works: Spark and Delta Lake on Java 17, without Databricks."""

from delta.tables import DeltaTable

COLUMNS = "engine_id string, cycle int, temperature double"


def upsert(spark, path, rows):
    """MERGE on the natural key, the same pattern every real job will use."""
    updates = spark.createDataFrame(rows, COLUMNS)
    (
        DeltaTable.forPath(spark, path)
        .alias("t")
        .merge(updates.alias("u"), "t.engine_id = u.engine_id AND t.cycle = u.cycle")
        .whenMatchedUpdateAll()
        .whenNotMatchedInsertAll()
        .execute()
    )


def read(spark, path):
    rows = spark.read.format("delta").load(path).orderBy("engine_id", "cycle").collect()
    return [tuple(row) for row in rows]


def test_spark_runs_on_java_17(spark):
    version = spark.sparkContext._jvm.java.lang.System.getProperty("java.version")
    assert version.startswith("17.")


def test_delta_merge_updates_inserts_and_is_safe_to_rerun(spark, tmp_path):
    path = str(tmp_path / "readings")
    start = [("E1", 1, 500.0), ("E1", 2, 501.0)]
    spark.createDataFrame(start, COLUMNS).write.format("delta").save(path)

    changes = [("E1", 2, 999.0), ("E2", 1, 400.0)]
    expected = [("E1", 1, 500.0), ("E1", 2, 999.0), ("E2", 1, 400.0)]

    upsert(spark, path, changes)
    assert read(spark, path) == expected

    # Running the same merge again must change nothing. Every job depends on this.
    upsert(spark, path, changes)
    assert read(spark, path) == expected


def test_delta_keeps_old_versions(spark, tmp_path):
    path = str(tmp_path / "versions")
    spark.createDataFrame([("E1", 1, 500.0)], COLUMNS).write.format("delta").save(path)
    upsert(spark, path, [("E1", 1, 999.0)])

    original = spark.read.format("delta").option("versionAsOf", 0).load(path).collect()
    assert [tuple(row) for row in original] == [("E1", 1, 500.0)]
