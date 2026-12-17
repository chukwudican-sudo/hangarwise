"""Turn the measured results into docs/benchmarks.md.

  python -m benchmarks.report

Every number and every comparison in the report is worked out here from the result files. The fixed
sentences only describe how it was measured.
"""

from statistics import median

from benchmarks.clustering import NAME as CLUSTERING
from benchmarks.pipeline_speed import NAME as SPEED
from benchmarks.planner import NAME as PLANNER
from benchmarks.refresh import NAME as REFRESH
from benchmarks.refresh import STEPS
from benchmarks.results import FOLDER, load
from benchmarks.spark_vs_pandas import NAME as SPARK

REPORT = FOLDER.parent / "benchmarks.md"
LABELS = {"pandas": "pandas", "spark": "Spark"}
GAVE_UP = {
    "over_memory": "stopped, over the memory budget",
    "over_time": "stopped, over 30 minutes",
}


def _seconds(value: float) -> str:
    if value < 1:
        return f"{value:.3f} s"
    return f"{value:.1f} s" if value < 120 else f"{value / 60:.1f} min"


def _source(context: dict[str, str]) -> str:
    return (
        f"Made by `{context['command']}` on {context['date']}, commit `{context['commit']}`,"
        f" on {context['machine']}. Data: {context['data']}."
    )


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    line = "| " + " | ".join(header) + " |"
    return [line, "|" + " --- |" * len(header), *("| " + " | ".join(r) + " |" for r in rows)]


def middle(runs: list[dict], size: int, engine: str) -> dict | None:
    """The middle time, the range and the highest memory. None if this combination gave up."""
    mine = [r for r in runs if r["engines"] == size and r["engine"] == engine]
    if not mine or any(r["outcome"] != "ok" for r in mine):
        return None
    times = [r["seconds"] for r in mine]
    return {
        "seconds": median(times),
        "low": min(times),
        "high": max(times),
        "peak_gb": max(r["peak_gb"] for r in mine),
        "runs": len(mine),
    }


def verdict(runs: list[dict], sizes: list[int]) -> str:
    """Who was faster at which size, in words."""
    faster = {}
    for size in sizes:
        pandas, spark = middle(runs, size, "pandas"), middle(runs, size, "spark")
        if pandas and spark:
            faster[size] = "pandas" if pandas["seconds"] <= spark["seconds"] else "spark"
        elif pandas or spark:
            faster[size] = "pandas" if pandas else "spark"
    won = {e: [s for s in sizes if faster.get(s) == e] for e in LABELS}

    def named(found: list[int]) -> str:
        return " and ".join(f"{size:,}" for size in found)

    if not won["spark"]:
        return f"pandas was faster at every size measured, up to {max(sizes):,} engines."
    if not won["pandas"]:
        return "Spark was faster at every size measured."
    only = [s for s in won["spark"] if middle(runs, s, "pandas") is None]
    text = f"pandas was faster at {named(won['pandas'])} engines, Spark at {named(won['spark'])}."
    if only:
        text += f" At {named(only)} engines, pandas didn't finish within the memory budget."
    return text


def spark_section(results: dict) -> list[str]:
    runs = results["runs"]
    sizes = sorted(int(size) for size in results["fleets"])
    rows = []
    for size in sizes:
        fleet = results["fleets"][str(size)]
        for engine in LABELS:
            found = middle(runs, size, engine)
            mine = [r for r in runs if r["engines"] == size and r["engine"] == engine]
            if found:
                time = _seconds(found["seconds"])
                spread = f"{_seconds(found['low'])} to {_seconds(found['high'])}"
                memory = f"{found['peak_gb']:.1f} GB"
            else:
                time = next((GAVE_UP[r["outcome"]] for r in mine if r["outcome"] != "ok"), "–")
                spread, memory = "–", "–"
            rows.append(
                [f"{size:,}", f"{fleet['readings']:,}", LABELS[engine], time, spread, memory]
            )
    steps = []
    for size in sizes:
        for engine in LABELS:
            mine = [r for r in runs if r["engines"] == size and r["engine"] == engine]
            if middle(runs, size, engine):
                parts = [
                    median(r["steps"].get(name, 0) for r in mine)
                    for name in ("start", "readings", "flags", "features")
                ]
                steps.append(
                    [f"{size:,}", LABELS[engine], *(_seconds(p) if p else "–" for p in parts)]
                )
    return [
        "## Spark or pandas?",
        "",
        verdict(runs, sizes),
        "",
        "The same work, from landing files to clean readings, quarantined copies, untrusted sensor"
        " values and features. Spark uses the functions of the pipeline itself. The pandas version"
        " (`benchmarks/in_pandas.py`) is the simple one: everything in memory at once. A test"
        " proves that both give the same answer.",
        "",
        *_table(["Engines", "Readings", "Version", "Time", "Range", "Highest memory"], rows),
        "",
        "Where the time goes (middle values; Spark also needs time to start):",
        "",
        *_table(["Engines", "Version", "Start", "Readings", "Flags", "Features"], steps),
        "",
        "What this does and doesn't show:",
        "",
        "- Both ran on one laptop. Spark used 4 cores, pandas mostly uses one. Spark's real"
        " strength, spreading work over many machines, isn't measured here.",
        f"- Every run was a fresh program, with a budget of {results['budget_gb']:.0f} GB of"
        " memory. Spark was told to use at most 4 GB for its data.",
        "- A cleverer pandas program could work through the engines in groups and need less memory."
        " That is more code to write and to test, and Spark does it by itself.",
        "- Every engine flew 100 times. The engines are copies of NASA's train engines with a"
        " little noise.",
        "",
        _source(results["context"]),
        "",
    ]


def refresh_section(results: dict) -> list[str]:
    rows, steps = [], []
    for full in results["everything"]:
        size = full["days"]
        new = [r["steps"] for r in results["new_day"] if r["days"] == size]
        one = median(sum(s.values()) for s in new)
        everything = sum(full["steps"].values())
        rows.append(
            [
                f"{size}",
                _seconds(one),
                _seconds(everything),
                f"{everything / one:.0f} times",
                _seconds(everything / size),
            ]
        )
        steps.append(
            [f"{size}", "new day", *(_seconds(median(s[name] for s in new)) for name in STEPS)]
        )
        steps.append([f"{size}", "everything", *(_seconds(full["steps"][n]) for n in STEPS)])
        share = (full["steps"]["checks"] + full["steps"]["snapshots"]) / everything
        gold_one = median(s["gold"] for s in new)
    return [
        "## Only the new day, or everything again?",
        "",
        "The simulated fleet of 240 aircraft. After so many days, either one new day is added to"
        " the tables, or all of them are built again from the landing files.",
        "",
        *_table(
            ["Days", "One new day", "Everything", "Everything takes", "Everything, per day"], rows
        ),
        "",
        *_table(["Days", "", *(name.capitalize() for name in STEPS)], steps),
        "",
        f"- Both ways end with the same content in all {results['tables_compared']} tables, checked"
        " value by value with a checksum.",
        f"- The quality checks and the frozen snapshots are made day by day, also in a full"
        f" rebuild, because every day is judged on what was known on that day. After {size} days"
        f" they take {share:.0%} of a full rebuild.",
        f"- Per day, a full rebuild of {size} days takes {_seconds(everything / size)}, against"
        f" {_seconds(one)} for one new day. So catching up many days at once is"
        f" {'cheaper' if everything / size < one else 'not cheaper'} than running them one by"
        f" one. Gold, for example, takes {_seconds(gold_one)} for one new day and"
        f" {_seconds(full['steps']['gold'])} for all {size} days at once.",
        "- One new day is the middle of three days in a row. Everything was measured once.",
        "- Spark's own start isn't included. It is the same for both.",
        "",
        _source(results["context"]),
        "",
    ]


def planner_section(results: dict) -> list[str]:
    rows = [
        [
            f"{r['base_size']:,}",
            f"{r['swaps_planned']:.0f}",
            _seconds(r["median_s"]),
            _seconds(r["worst_s"]),
            f"{r['proved_best']} of {r['evenings']}",
            f"{r['fallbacks'] + r['infeasible']}",
        ]
        for r in results["sizes"]
    ]
    first, last = results["sizes"][0], results["sizes"][-1]
    return [
        "## How big can the planner get?",
        "",
        "One plan for the next 30 days, for one base. The evenings come from simulated validation"
        " fleets with 30 aircraft per base. Bigger bases are several of those put together, with"
        " all their crews, slots and spares.",
        "",
        *_table(
            ["Aircraft", "Swaps planned", "Time", "Slowest", "Proved best", "Fallback or no plan"],
            rows,
        ),
        "",
        "- The solver uses one core. Every plan is also checked by separate code, which isn't"
        " included in the time.",
        f"- {last['base_size'] // first['base_size']} times as many aircraft take"
        f" {last['median_s'] / first['median_s']:.0f} times as long.",
        "- Bases with several engine models, where not every spare fits, weren't tested.",
        "",
        _source(results["context"]),
        "",
    ]


def _days(count: int) -> str:
    return f"The {count} day" if count == 1 else f"The {count} days"


def speed_section(results: dict) -> list[str]:
    summary = results["summary"]

    def row(label: str, key: str, show) -> list[str]:
        values = summary[key]
        return [label, show(values["median"]), show(values["min"]), show(values["max"])]

    rows = [
        row("Landing files to gold", "landing_to_gold_s", _seconds),
        row("The Databricks job", "job_s", _seconds),
        row("of which starting up", "setup_s", _seconds),
        row("of which working", "execution_s", _seconds),
        row("Flights in the day", "flights", lambda value: f"{value:,.0f}"),
    ]
    stopped = [day for day in results["days"] if day["waited_for_correction_s"]]
    waits = " and ".join(_seconds(day["waited_for_correction_s"]) for day in stopped)
    after = " and ".join(_seconds(day["landing_to_gold_s"]) for day in stopped)
    return [
        "## How fast does a day reach gold on Databricks?",
        "",
        f"Read from the real replay of {summary['days']} simulated days, nothing run again. One"
        " Databricks job per day takes that day's landing files through bronze, silver, the"
        " quality checks and gold, up to the frozen decision. Measured from the moment the last"
        " file of the day had landed until the logbook said the day was finished.",
        "",
        *_table(["", "Middle", "Fastest", "Slowest"], rows),
        "",
        f"- Over all days, {summary['flights_per_second_of_work']:.1f} flights per second of work.",
        f"- {_days(len(stopped))} the quality gate stopped {'is' if len(stopped) == 1 else 'are'}"
        f" left out of the times. {'It' if len(stopped) == 1 else 'They'} waited {waits} for a"
        f" corrected file, which a person sends, and then took {after}.",
        "- The times include Airflow noticing the new files and the start-up of serverless"
        " compute. Free Edition shares its compute, so the same job can take longer on another"
        " day.",
        "",
        _source(results["context"]),
        "",
    ]


def _megabytes(count: float, decimals: int = 0) -> str:
    return f"{count / 1e6:,.{decimals}f} MB"


def clustering_section(results: dict) -> list[str]:
    copies = results["copies"]
    states = {
        "The real gold table": results["gold"],
        f"{copies} copies, as appended": results["before"],
        f"{copies} copies, after OPTIMIZE": results["after"],
    }

    def middle_of(measured: dict, query: str, key: str) -> float:
        # Every run asks about another engine or day, so the counts differ a little.
        return median(run[key] for run in measured["queries"][query]["runs"])

    rows = [
        [
            query.capitalize(),
            state,
            f"{measured['layout']['files']:,}",
            _megabytes(middle_of(measured, query, "read_bytes"), 1),
            f"{middle_of(measured, query, 'rows_read'):,.0f}",
            _seconds(measured["queries"][query]["middle_ms"] / 1000),
        ]
        for query in ("one engine", "one day")
        for state, measured in states.items()
    ]
    gold, before, after = results["gold"], results["before"], results["after"]
    every = [run for m in states.values() for q in m["queries"].values() for run in q["runs"]]
    total, slowest = len(every), max(run["total_ms"] for run in every)

    def change(query: str) -> str:
        was = middle_of(before, query, "read_bytes")
        now = middle_of(after, query, "read_bytes")
        ratio = max(was, now) / min(was, now)
        direction = "less" if now < was else "more"
        return (
            f"{_megabytes(was, 1)} read as appended, {_megabytes(now, 1)} after OPTIMIZE:"
            f" {ratio:.0f} times {direction}"
        )

    return [
        "## Does clustering help the dashboards' queries?",
        "",
        "Two queries of the kind the dashboards send: one engine's features over time (the"
        " engine page), and the whole fleet on one simulated day. The table is engine_features,"
        " clustered by engine and time, like all of gold. Each query ran"
        f" {len(after['queries']['one engine']['runs'])} times, for different engines and days;"
        " the table shows the middle value.",
        "",
        f"At the project's real size the table is {gold['layout']['files']:,}"
        f" file{'' if gold['layout']['files'] == 1 else 's'} of"
        f" {_megabytes(gold['layout']['bytes'])}, so every query reads it and the layout can't"
        f" matter. To see where it starts to, a copy with {copies} times the data"
        f" ({results['rows']:,} rows) was appended one simulated day at a time, like the pipeline"
        " does, and measured before and after OPTIMIZE.",
        "",
        *_table(["Query", "Table", "Files", "Data read", "Rows read", "Middle time"], rows),
        "",
        f"- One engine: {change('one engine')}.",
        f"- One day: {change('one day')}. Appending day by day keeps each day in few files;"
        " clustering by engine first puts each engine together instead. Which layout is better"
        " depends on which question is asked most.",
        f"- The slowest of all {total} queries took {_seconds(slowest / 1000)}. Free Edition's"
        " compute is shared, so differences that small say little. The data read comes from"
        " Databricks' query history and doesn't depend on that. No answer came from the result"
        " cache.",
        "- Databricks' count of files read was 0 for many of the engine queries, although rows"
        " were read, so the data read is used instead.",
        "- The copies are synthetic: the same simulated engines, each with its own id.",
        "",
        _source(results["context"]),
        "",
    ]


SECTIONS = {
    SPARK: spark_section,
    REFRESH: refresh_section,
    PLANNER: planner_section,
    SPEED: speed_section,
    CLUSTERING: clustering_section,
}


def build() -> str:
    lines = [
        "# Benchmarks",
        "",
        "How fast, how much memory, and from which size on. Every number comes from a script in"
        " `benchmarks/`, and the raw results are in `docs/benchmarks/`. Made by"
        " `python -m benchmarks.report`.",
        "",
        "All engines are simulated: NASA C-MAPSS data, with synthetic copies.",
        "",
    ]
    for name, section in SECTIONS.items():
        if results := load(name):
            lines += section(results)
    lines += [
        "## Measured elsewhere",
        "",
        "- Data problems caught: [data-quality-report.md](data-quality-report.md)",
        "- How good the predictions are: [official-test-report.md](official-test-report.md) and"
        " [calibration-study.md](calibration-study.md)",
        "- What the plans achieve: [backtest-report.md](backtest-report.md),"
        " [sensitivity-report.md](sensitivity-report.md) and"
        " [scenarios-report.md](scenarios-report.md)",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    REPORT.write_text(build())
    print(f"wrote {REPORT.name}")
