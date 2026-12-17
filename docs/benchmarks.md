# Benchmarks

How fast, how much memory, and from which size on. Every number comes from a script in `benchmarks/`, and the raw results are in `docs/benchmarks/`. Made by `python -m benchmarks.report`.

All engines are simulated: NASA C-MAPSS data, with synthetic copies.

## Spark or pandas?

pandas was faster at 100 and 1,000 and 10,000 engines, Spark at 50,000. At 50,000 engines, pandas didn't finish within the memory budget.

The same work, from landing files to clean readings, quarantined copies, untrusted sensor values and features. Spark uses the functions of the pipeline itself. The pandas version (`benchmarks/in_pandas.py`) is the simple one: everything in memory at once. A test proves that both give the same answer.

| Engines | Readings | Version | Time | Range | Highest memory |
| --- | --- | --- | --- | --- | --- |
| 100 | 10,000 | pandas | 1.4 s | 1.3 s to 1.6 s | 0.1 GB |
| 100 | 10,000 | Spark | 22.2 s | 19.3 s to 26.4 s | 1.5 GB |
| 1,000 | 100,000 | pandas | 4.2 s | 4.0 s to 5.6 s | 0.7 GB |
| 1,000 | 100,000 | Spark | 26.7 s | 22.6 s to 39.1 s | 1.9 GB |
| 10,000 | 1,000,000 | pandas | 37.2 s | 34.8 s to 42.2 s | 5.7 GB |
| 10,000 | 1,000,000 | Spark | 88.5 s | 77.7 s to 96.2 s | 4.9 GB |
| 50,000 | 5,000,000 | pandas | stopped, over the memory budget | – | – |
| 50,000 | 5,000,000 | Spark | 6.7 min | 6.6 min to 7.4 min | 5.2 GB |

Where the time goes (middle values; Spark also needs time to start):

| Engines | Version | Start | Readings | Flags | Features |
| --- | --- | --- | --- | --- | --- |
| 100 | pandas | – | 0.330 s | 0.120 s | 0.340 s |
| 100 | Spark | 5.4 s | 6.0 s | 3.3 s | 6.5 s |
| 1,000 | pandas | – | 1.2 s | 0.360 s | 1.9 s |
| 1,000 | Spark | 4.2 s | 6.1 s | 4.2 s | 11.8 s |
| 10,000 | pandas | – | 11.6 s | 4.5 s | 19.3 s |
| 10,000 | Spark | 3.2 s | 14.5 s | 12.3 s | 54.7 s |
| 50,000 | Spark | 4.0 s | 62.2 s | 68.7 s | 4.7 min |

What this does and doesn't show:

- Both ran on one laptop. Spark used 4 cores, pandas mostly uses one. Spark's real strength, spreading work over many machines, isn't measured here.
- Every run was a fresh program, with a budget of 6 GB of memory. Spark was told to use at most 4 GB for its data.
- A cleverer pandas program could work through the engines in groups and need less memory. That is more code to write and to test, and Spark does it by itself.
- Every engine flew 100 times. The engines are copies of NASA's train engines with a little noise.

Made by `python -m benchmarks.spark_vs_pandas` on 2026-12-14, commit `588fda6`, on Apple M4, 10 cores, 16 GB memory. Data: NASA C-MAPSS, sha256 74bef434a34db25c.

## Only the new day, or everything again?

The simulated fleet of 240 aircraft. After so many days, either one new day is added to the tables, or all of them are built again from the landing files.

| Days | One new day | Everything | Everything takes | Everything, per day |
| --- | --- | --- | --- | --- |
| 30 | 26.8 s | 4.9 min | 11 times | 9.9 s |
| 60 | 29.3 s | 10.5 min | 21 times | 10.5 s |
| 90 | 28.7 s | 16.4 min | 34 times | 10.9 s |

| Days |  | Bronze | Silver | Checks | Gold | Snapshots |
| --- | --- | --- | --- | --- | --- | --- |
| 30 | new day | 1.2 s | 4.0 s | 4.6 s | 10.2 s | 5.5 s |
| 30 | everything | 10.5 s | 9.6 s | 2.1 min | 10.7 s | 2.3 min |
| 60 | new day | 2.7 s | 4.3 s | 5.0 s | 11.5 s | 6.0 s |
| 60 | everything | 12.8 s | 9.5 s | 4.4 min | 16.2 s | 5.4 min |
| 90 | new day | 2.3 s | 4.2 s | 4.8 s | 11.8 s | 5.2 s |
| 90 | everything | 15.7 s | 11.8 s | 7.8 min | 13.5 s | 7.8 min |

- Both ways end with the same content in all 18 tables, checked value by value with a checksum.
- The quality checks and the frozen snapshots are made day by day, also in a full rebuild, because every day is judged on what was known on that day. After 90 days they take 96% of a full rebuild.
- Per day, a full rebuild of 90 days takes 10.9 s, against 28.7 s for one new day. So catching up many days at once is cheaper than running them one by one. Gold, for example, takes 11.8 s for one new day and 13.5 s for all 90 days at once.
- One new day is the middle of three days in a row. Everything was measured once.
- Spark's own start isn't included. It is the same for both.

Made by `python -m benchmarks.refresh` on 2026-12-14, commit `588fda6`, on Apple M4, 10 cores, 16 GB memory. Data: NASA C-MAPSS, sha256 74bef434a34db25c.

## How big can the planner get?

One plan for the next 30 days, for one base. The evenings come from simulated validation fleets with 30 aircraft per base. Bigger bases are several of those put together, with all their crews, slots and spares.

| Aircraft | Swaps planned | Time | Slowest | Proved best | Fallback or no plan |
| --- | --- | --- | --- | --- | --- |
| 30 | 14 | 0.004 s | 0.007 s | 60 of 60 | 0 |
| 60 | 28 | 0.007 s | 0.010 s | 60 of 60 | 0 |
| 120 | 55 | 0.012 s | 0.017 s | 60 of 60 | 0 |
| 240 | 114 | 0.029 s | 0.050 s | 60 of 60 | 0 |
| 480 | 228 | 0.070 s | 0.090 s | 60 of 60 | 0 |
| 960 | 452 | 0.152 s | 0.247 s | 60 of 60 | 0 |

- The solver uses one core. Every plan is also checked by separate code, which isn't included in the time.
- 32 times as many aircraft take 37 times as long.
- Bases with several engine models, where not every spare fits, weren't tested.

Made by `python -m benchmarks.planner` on 2026-12-14, commit `588fda6`, on Apple M4, 10 cores, 16 GB memory. Data: NASA C-MAPSS, sha256 74bef434a34db25c.

## How fast does a day reach gold on Databricks?

Read from the real replay of 90 simulated days, nothing run again. One Databricks job per day takes that day's landing files through bronze, silver, the quality checks and gold, up to the frozen decision. Measured from the moment the last file of the day had landed until the logbook said the day was finished.

|  | Middle | Fastest | Slowest |
| --- | --- | --- | --- |
| Landing files to gold | 2.6 min | 2.0 min | 3.7 min |
| The Databricks job | 2.3 min | 108.4 s | 3.5 min |
| of which starting up | 2.0 s | 1.0 s | 4.0 s |
| of which working | 2.2 min | 105.0 s | 3.5 min |
| Flights in the day | 452 | 433 | 475 |

- Over all days, 3.4 flights per second of work.
- The 2 days the quality gate stopped are left out of the times. They waited 14.7 min and 2.7 min for a corrected file, which a person sends, and then took 3.7 min and 2.4 min.
- The times include Airflow noticing the new files and the start-up of serverless compute. Free Edition shares its compute, so the same job can take longer on another day.

Made by `python -m benchmarks.pipeline_speed` on 2026-12-16, commit `fd989ca`, on Databricks Free Edition, serverless jobs, read from this Mac. Data: NASA C-MAPSS, sha256 74bef434a34db25c.

## Does clustering help the dashboards' queries?

Two queries of the kind the dashboards send: one engine's features over time (the engine page), and the whole fleet on one simulated day. The table is engine_features, clustered by engine and time, like all of gold. Each query ran 5 times, for different engines and days; the table shows the middle value.

At the project's real size the table is 1 file of 25 MB, so every query reads it and the layout can't matter. To see where it starts to, a copy with 50 times the data (3,176,400 rows) was appended one simulated day at a time, like the pipeline does, and measured before and after OPTIMIZE.

| Query | Table | Files | Data read | Rows read | Middle time |
| --- | --- | --- | --- | --- | --- |
| One engine | The real gold table | 1 | 0.8 MB | 150 | 0.323 s |
| One engine | 50 copies, as appended | 93 | 39.2 MB | 150 | 0.464 s |
| One engine | 50 copies, after OPTIMIZE | 6 | 6.5 MB | 150 | 0.414 s |
| One day | The real gold table | 1 | 0.6 MB | 456 | 0.317 s |
| One day | 50 copies, as appended | 93 | 0.3 MB | 22,800 | 0.350 s |
| One day | 50 copies, after OPTIMIZE | 6 | 5.2 MB | 22,800 | 0.356 s |

- One engine: 39.2 MB read as appended, 6.5 MB after OPTIMIZE: 6 times less.
- One day: 0.3 MB read as appended, 5.2 MB after OPTIMIZE: 17 times more. Appending day by day keeps each day in few files; clustering by engine first puts each engine together instead. Which layout is better depends on which question is asked most.
- The slowest of all 30 queries took 0.495 s. Free Edition's compute is shared, so differences that small say little. The data read comes from Databricks' query history and doesn't depend on that. No answer came from the result cache.
- Databricks' count of files read was 0 for many of the engine queries, although rows were read, so the data read is used instead.
- The copies are synthetic: the same simulated engines, each with its own id.

Made by `python -m benchmarks.clustering` on 2026-12-16, commit `377f2c5`, on Databricks Free Edition, the 2X-Small serverless SQL warehouse. Data: NASA C-MAPSS, sha256 74bef434a34db25c.

## Measured elsewhere

- Data problems caught: [data-quality-report.md](data-quality-report.md)
- How good the predictions are: [official-test-report.md](official-test-report.md) and [calibration-study.md](calibration-study.md)
- What the plans achieve: [backtest-report.md](backtest-report.md), [sensitivity-report.md](sensitivity-report.md) and [scenarios-report.md](scenarios-report.md)
