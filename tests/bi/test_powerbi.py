"""Power BI only runs on Windows, so everything that can be checked without it is checked here."""

import itertools
import json
import re

import pandas as pd
import pytest

from bi.export import FOLDER as EXPORTED_FOLDER
from bi.export import TABLES as EXPORTED
from bi.powerbi import build
from bi.powerbi.model import HEADLINE, MEASURES, RELATIONSHIPS, SORT_BY, TABLES
from bi.powerbi.pages import BANNER, PAGES
from pipelines.gold import SQL
from simulator.config import load_config
from simulator.source import REPO

VISUALS = [(page, visual) for page in PAGES for visual in page.visuals]
NAMES = [f"{page.name}-{visual.name}" for page, visual in VISUALS]
MEASURE_NAMES = {measure.name for measure in MEASURES}


def exists(name: str) -> bool:
    column = build.split(name)
    return column[1] in TABLES[column[0]] if column else name in MEASURE_NAMES


# --- The model ------------------------------------------------------------------------------------


@pytest.mark.parametrize("measure", MEASURES, ids=lambda measure: measure.name)
def test_measures_only_use_columns_and_measures_that_exist(measure):
    columns = re.findall(r"(\w+)\[(\w+)\]", measure.dax)
    for table, column in columns:
        assert column in TABLES[table], f"{table}[{column}]"
    for other in re.findall(r"(?<!\w)\[([^\]]+)\]", measure.dax):
        assert other in MEASURE_NAMES
    for table in re.findall(r"(?:COUNTROWS|REMOVEFILTERS|ALL) \( (\w+) \)", measure.dax):
        assert table in TABLES
    assert measure.dax.count("(") == measure.dax.count(")")
    assert measure.about


def test_relationships_go_from_a_fact_to_a_dimension():
    """One direction only, and one way to get from a dimension to a fact, as the spec asks."""
    assert len(set(RELATIONSHIPS)) == len(RELATIONSHIPS) > 20
    dimensions = {other for _, _, other in RELATIONSHIPS}
    assert dimensions == {"dim_date", "dim_base", "dim_scenario", "bi_aircraft"}
    for table, key, other in RELATIONSHIPS:
        assert table not in dimensions, "a chain of dimensions can filter in two ways"
        assert TABLES[table][key] == TABLES[other][key]
    text = (build.HERE / "Hangarwise.SemanticModel/definition/relationships.tmdl").read_text()
    assert "bothDirections" not in text


def test_every_table_is_exported_and_described():
    contract = (REPO / "docs" / "contracts" / "dashboards.md").read_text()
    for name in TABLES:
        assert name in EXPORTED
        assert name in contract


def test_views_deliver_every_column_the_report_reads():
    for path in (SQL / "bi").glob("*.sql"):
        text = path.read_text()
        for column in TABLES[path.stem]:
            assert re.search(rf"\b{column}\b", text), f"{path.stem}.{column}"
    for (table, column), by in SORT_BY.items():
        assert {column, by} <= set(TABLES[table])


def test_the_five_headline_numbers_match_the_contract():
    contract = (REPO / "docs" / "contracts" / "dashboards.md").read_text()
    assert len(HEADLINE) == 5
    first_page = {name for visual in PAGES[0].visuals for name in visual.fields.get("Values", [])}
    for name in HEADLINE:
        assert name in MEASURE_NAMES and f"| {name} |" in contract
        assert name in first_page


# --- The pages ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("page", "visual"), VISUALS, ids=NAMES)
def test_every_visual_only_uses_fields_that_exist(page, visual):
    for name in itertools.chain(*visual.fields.values()):
        assert exists(name), name
    if visual.sort:
        assert exists(visual.sort[0])
    for name in visual.colours:
        assert name == "" or exists(name), name
    if visual.only:
        assert exists(visual.only[0])


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_nothing_overlaps_or_falls_off_the_page(page):
    for visual in page.visuals:
        left, top, width, height = visual.place
        assert left >= 0 and top >= 0
        assert left + width <= build.WIDTH and top + height <= build.HEIGHT, visual.name
    # A text box can be longer than its text, so only its left half has to stay free.
    for a, b in itertools.combinations(page.visuals, 2):
        boxes = []
        for visual in (a, b):
            left, top, width, height = visual.place
            boxes.append((left, top, width // (2 if visual.kind == "textbox" else 1), height))
        (x1, y1, w1, h1), (x2, y2, w2, h2) = boxes
        apart = x1 + w1 <= x2 or x2 + w2 <= x1 or y1 + h1 <= y2 or y2 + h2 <= y1
        assert apart or "textbox" in (a.kind, b.kind) and a.kind == b.kind, (a.name, b.name)


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_every_page_says_that_the_data_are_simulated(page):
    assert "NASA C-MAPSS simulated engine data" in BANNER
    assert BANNER in [visual.text[0] for visual in page.visuals if visual.text]


def test_comparison_shows_one_scenario_at_a_time():
    """Without a chosen scenario, an average over all 15 would look like a result."""
    for page in PAGES:
        used = {build.split(n) for v in page.visuals for names in v.fields.values() for n in names}
        facts = {column[0] for column in used if column}
        measures = {n for v in page.visuals for names in v.fields.values() for n in names}
        dax = " ".join(m.dax for m in MEASURES if m.name in measures)
        if any("scenario_key" in TABLES[t] and t in dax for t in TABLES) or any(
            "scenario_key" in TABLES[t] and t != "dim_scenario" for t in facts
        ):
            slicers = {v.fields["Values"][0]: v.chosen for v in page.visuals if v.kind == "slicer"}
            assert slicers["dim_scenario[crews_per_base]"] == [3]
            assert slicers["dim_scenario[shop_days]"] == [10]


# --- The files ------------------------------------------------------------------------------------


def test_files_in_the_repo_are_up_to_date(tmp_path):
    """Someone changed the description but forgot to run python -m bi.powerbi.build."""
    build.build(
        tmp_path, "your-workspace.cloud.databricks.com", "/sql/1.0/warehouses/your-warehouse"
    )
    made = {p.relative_to(tmp_path): p.read_text() for p in tmp_path.rglob("*") if p.is_file()}
    for path, text in made.items():
        assert (build.HERE / path).read_text() == text, path
    kept = [
        p
        for part in ("Report", "SemanticModel")
        for p in (build.HERE / f"Hangarwise.{part}").rglob("*")
    ]
    assert {p.relative_to(build.HERE) for p in kept if p.is_file()} <= set(made)


def test_no_workspace_address_in_the_repo():
    for path in build.HERE.rglob("*"):
        if path.is_file() and path.suffix != ".pyc":
            assert not re.search(r"dbc-[0-9a-f]{8}", path.read_text()), path


def test_every_file_is_valid_json_with_unique_names():
    names = []
    for path in build.HERE.rglob("*.json"):
        content = json.loads(path.read_text())
        if path.name == "visual.json":
            assert content["name"] == path.parent.name
            names.append((path.parents[2].name, content["name"]))
    assert len(names) == len(set(names)) == len(VISUALS)


def test_no_table_has_a_name_that_power_bi_refuses():
    """Power BI Desktop won't open a model with a table called "Measures" (found on 2026-12-16)."""
    tables = build.HERE / "Hangarwise.SemanticModel" / "definition" / "tables"
    names = [path.stem for path in tables.glob("*.tmdl")]
    assert build.MEASURE_TABLE in names
    assert "measures" not in {name.lower() for name in names}


def test_the_calendar_holds_exactly_the_days_the_tables_use():
    """The day slider starts on the last day of the calendar. A later, empty day made the
    "this evening" numbers blank in Power BI (found on 2026-12-16)."""
    days = load_config().days
    text = (build.HERE / "Hangarwise.SemanticModel/definition/tables/dim_date.tmdl").read_text()
    assert f"[simulated_day] >= 1 and [simulated_day] <= {days}" in text
    folder = EXPORTED_FOLDER
    if not (folder / "dim_date.parquet").exists():
        pytest.skip("needs python -m bi.export")
    calendar = pd.read_parquet(folder / "dim_date.parquet")
    kept = set(calendar.loc[calendar["simulated_day"].between(1, days), "date_key"])
    assert len(kept) == days
    for path in folder.glob("*.parquet"):
        table = pd.read_parquet(path)
        if "date_key" in table and path.stem != "dim_date":
            assert set(table["date_key"]) <= kept, path.stem
