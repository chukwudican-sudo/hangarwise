# 18. Dashboards written as code

Date: 2026-12-14. Status: accepted.

## Context
Power BI Desktop only runs on Windows, and this project is built on a Mac. A dashboard made by clicking is also a black box: nobody can review a change, and nothing notices when a page still uses a column that is gone.

## Decision
- **Text formats.** Power BI stores a report as text (PBIP, with TMDL for the model and PBIR for the pages), and Tableau publishes a schema for its workbooks. Both files are written by a Python script from one short description of the tables, measures, pages and charts.
- **Tests without opening them.** Every field on a page must exist in the model, every model column in gold, and all relationships go one way. The files were also checked against Microsoft's and Tableau's own schemas. Tableau's published schema holds every file format at once, so the real Tableau app has the last word: it refused two attributes that the schema asks for (see `bi/tableau/build.py`).
- **Import, not a live connection.** The reports keep a copy of the data. The replay is finished, so nothing changes any more, and Free Edition has a daily limit that visitors shouldn't use up.
- **The same numbers everywhere.** Five headline numbers are worked out by SQL, from the exported files and from the simulator (`python -m bi.reconcile`). Power BI has to show the same ones.
- **Tableau gets flat files.** Three small files without joins. Running totals are added up in Python, so a filter can't change them.
- **Tableau's own data format.** Tableau Public refuses a workbook whose data is plain CSV (found on 2026-12-16). Each file therefore goes into the package twice: as CSV, which anyone can read, and as a Tableau extract (`.hyper`), which the charts use. The extracts are written with Tableau's free Hyper API, an addition to the spec's list.
- **A login that can only read gold**, for the export and for Power BI.

## Consequences
- The files can be correct and still look wrong. Someone has to open them, in Power BI on Windows and in Tableau, before they are published.
- A change made by clicking is lost at the next build, unless it is also made in the description.
- The workspace address isn't in the repo, so Power BI asks for it.

## Alternatives
- **Make the extracts by hand in Tableau:** no extra library, but every rebuild would need the Windows PC again, and the data could drift from the description.
- **Build the pages by hand:** quicker for one page, but no review, no tests, and only on the Windows PC.
- **A live connection (DirectQuery):** always up to date, but every click would use the daily limit.
