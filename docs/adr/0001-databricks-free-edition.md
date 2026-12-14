# 1. Run on Databricks Free Edition, with local Spark as the backup

Date: 2026-12-13. Status: accepted.

## Context
The project needs Spark, Delta Lake, a model registry and a SQL warehouse, at no cost. Databricks Free Edition has all of them, but it has a daily usage quota, runs at most 5 job tasks at once, offers no support, and can change without notice.

## Decision
Run on Databricks Free Edition. Before using a feature, prove it works with the platform check. Keep every job able to run locally with PySpark and Delta Lake.

## Consequences
- `docs/platform-check.md` shows what was proved, and the fallback for each feature.
- Job code can't use Databricks-only features without a local alternative.
- Catalogs have to be created with SQL, because the API needs a storage address that Free Edition doesn't provide.
- Auto Loader loads what is waiting and stops. A stream that runs all the time isn't possible on serverless compute.
- Job start times vary from about 20 seconds to over 5 minutes, so time limits are generous.

## Alternatives
- **Azure Databricks:** the student credit is limited and is saved for another project.
- **Local Spark only:** free, but it has no Unity Catalog, job runs or SQL warehouse.
