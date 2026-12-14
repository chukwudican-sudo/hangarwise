# 3. Pin versions to match Databricks environment version 5

Date: 2026-12-13. Status: accepted.

## Context
Code that passes tests locally should behave the same on Databricks. Databricks fixes the Python side through an "environment version", but upgrades the Spark engine behind it whenever it likes.

## Decision
Use environment version 5 for every job: Python 3.12 and the PySpark 4.1 library. Locally, use Python 3.12, Java 17, PySpark 4.1.1 and Delta Lake 4.1.0. Pin every package in `requirements-dev.txt`.

## Consequences
- Local tests use the same Python version and the same PySpark generation as the jobs.
- The engine is not the same. It was Spark 4.2.0 on 2026-12-14, while the local tests run 4.1.1. The pipeline must not depend on behaviour that differs between them, and the CI smoke run on Databricks, planned for a later phase, will check the real engine.
- PySpark has to stay at 4.1.1. Delta 4.1.0 crashes on PySpark 4.1.4, which no longer has a class Delta uses.
- `pipelines/local_spark.py` selects Java 17 and the project's own Python, because the newer versions installed on a laptop break Spark.

## Alternatives
- **Environment version 6:** newer, but it would mean a newer local PySpark and Delta pair, with no feature the project needs.
