# 4. Keep dev and prod apart by name, in one catalog

Date: 2026-12-13. Status: accepted.

## Context
Dev and prod should never touch each other's data. Free Edition has only one workspace, so they can't be separate workspaces.

## Decision
Use one catalog, `assetiq`. Dev schemas and jobs get a `dev_` prefix, for example `assetiq.dev_bronze` and `assetiq.bronze`. Both are defined as targets in `bundle/databricks.yml`.

The dev target doesn't use the bundle setting `mode: development`. That mode puts the developer's username into every job name, and Airflow needs to find jobs by a fixed name. The dev target sets the prefix and pauses schedules itself.

## Consequences
- The same code deploys to both. Only the target name changes.
- The separation is by name and permissions, not by workspace, so it is weaker than in a company setup.
- With more than one developer, deploys to dev would overwrite each other. This project has one.

## Alternatives
- **Two catalogs:** also works, but it adds a second set of permissions to manage for the same result.
