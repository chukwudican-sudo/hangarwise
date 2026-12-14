# 5. Lock the truth data behind a separate login

Date: 2026-12-13. Status: accepted.

## Context
The backtest needs to know when each simulated engine will really fail. If the pipeline or the model could read that, every result would be worthless. A rule in the documentation isn't enough. The system should refuse.

## Decision
Use separate Databricks logins (service principals), each with only the access it needs:

| Login | Can read |
| --- | --- |
| `assetiq-pipeline` | Pipeline data. Never the truth data, and not the training labels either, because it makes the daily predictions |
| `assetiq-trainer` | Pipeline data and the training labels. Never the truth data |
| `assetiq-backtest` | Pipeline data and the truth data |
| `assetiq-simulator` | Landing files only. It plays the outside supplier and can drop new files |
| `assetiq-ci` | No project data. It only checks job definitions |

## Consequences
- The platform check proves it: the pipeline login is refused when it reads the truth data, both directly and inside a Spark job, and it can't give itself access.
- Jobs have to run under the right login. A job that runs as the workspace owner skips this protection, so pipeline jobs must not run as the owner once real data exists.
- The workspace owner can still read everything. This protects against mistakes, not against the owner.

## Alternatives
- **Keep the truth data outside Databricks:** this was the fallback if separate logins hadn't worked. It is safer against the owner's jobs, but splits the backtest across two systems.
