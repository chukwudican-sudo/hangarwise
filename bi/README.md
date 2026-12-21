# The dashboards

NASA C-MAPSS simulated engine data. The fleet, its bases and its costs are made up.

| Folder | What | Opens in |
| --- | --- | --- |
| [powerbi/](powerbi) | "Fleet Control Room", five pages | Power BI Desktop, Windows only, free |
| [tableau/](tableau) | Two of those pages, for anyone with a browser: [published here](https://public.tableau.com/app/profile/chukwudi.ndubuisi/viz/Hangarwise1/Fleetoverview) | Tableau Public, free |
| [Hangarwise-report.pdf](Hangarwise-report.pdf) | The five Power BI pages, exported on 2026-12-16 | Any PDF reader |

Both are generated from a description in Python, so they can be reviewed and tested without opening them: [powerbi/model.py](powerbi/model.py) and [powerbi/pages.py](powerbi/pages.py), and [tableau/build.py](tableau/build.py). What they read is in the [contract](../docs/contracts/dashboards.md).

## Open the Power BI report

You need Power BI Desktop from March 2026 or later, and a Databricks workspace where the pipeline has run.

1. Open `bi/powerbi/Hangarwise.pbip`.
2. Choose **Transform data**, then **Edit parameters**.
3. Fill in `Workspace` (the address, without `https://`) and `Warehouse` (in Databricks: **SQL Warehouses**, your warehouse, **Connection details**, **HTTP path**). Choose **OK**, then **Apply changes**.
4. Power BI asks how to sign in. Choose **Databricks Client Credentials** and enter the client ID and secret of the login `assetiq-reader`, which can read gold and nothing else. (Azure Active Directory is only for Databricks on Azure.)
5. If a bar says **Apply changes** or **Refresh now**, click it.

**Without Databricks:** set `ReadFrom` to `Files`, and `Folder` to the folder with the Parquet files from `python -m bi.export`.

**Check it:** the first page must show the five numbers in [bi-reconciliation.md](../docs/bi-reconciliation.md), with the slider at day 90.

## Build the Tableau workbook

```
python -m bi.export
python -m bi.tableau.build --package
```

This writes `data/bi/Hangarwise.twbx`, with the data inside, because Tableau Public can't connect to Databricks. Each table is in it twice: as CSV, to read, and as a Tableau extract (`.hyper`), which Tableau Public requires. Open it with Tableau Public 2026.1 or later, and publish it with **File > Save to Tableau Public As**.

## Change something

Change the description, then run `python -m bi.powerbi.build` or `python -m bi.tableau.build`. A test fails if the files in the repo are older than the description.
