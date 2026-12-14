# 9. Store raw lines in bronze and parse them in our own code

Date: 2026-12-14. Status: accepted.

## Context
On Databricks, Auto Loader can read JSON straight into columns. But Auto Loader only exists there. Local tests would then use a different reader than production, and would prove little about it.

## Decision
Read every file as plain text lines, with Auto Loader on Databricks and Spark's own file stream locally. All parsing happens in `pipelines/`, which runs the same in both places. Bronze keeps the raw line next to the parsed event time.

The arrival time comes from the file name, not from the clock. It is the simulated arrival, and it makes a rerun give the same result.

Silver looks at **every version** of a reading that ever landed, not only today's, and picks one by fixed rules:

1. A corrected file beats everything.
2. Otherwise the earliest arrival wins.
3. The file name breaks a tie.

## Consequences
- If a parsing rule turns out to be wrong, the raw lines are still there and silver can be built again.
- The result doesn't depend on the order or the number of runs. Tests load the days forwards, backwards and twice, and compare the tables.
- Bronze takes more space than typed columns would.
- Always ask for the Delta format by name. Without it, local Spark makes a Parquet table, and a second stream into that table skips its first batch without an error.

## Alternatives
- **Let Auto Loader parse the JSON:** less code, but untested outside Databricks.
- **Lakeflow Declarative Pipelines:** has quality rules built in, but can't run locally at all.
