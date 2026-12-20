"""What Tableau's own schema doesn't check: do all the names exist, and are the rows right?"""

import re
import xml.etree.ElementTree as ET
import zipfile

import pandas as pd
import pytest

from bi.powerbi.pages import BANDS, BANNER, POLICIES
from bi.tableau import build, data, extract
from simulator.source import REPO

ROOT = ET.fromstring(build.workbook().encode())
WORKSHEETS = {sheet.get("name"): sheet for sheet in ROOT.find("worksheets")}
DASHBOARDS = {page.get("name"): page for page in ROOT.find("dashboards")}
SOURCES = {source.get("name"): source for source in ROOT.find("datasources")}
# [source].[field], wherever it is written
REFERENCE = re.compile(r"\[(federated\.\w+|Parameters)\]\.\[([^\]]+)\]")


def references(element: ET.Element) -> set[tuple[str, str]]:
    text = ET.tostring(element, encoding="unicode").replace("&lt;", "<").replace("&gt;", ">")
    return set(REFERENCE.findall(text))


def test_the_file_in_the_repo_is_up_to_date():
    assert build.WORKBOOK.read_text() == build.workbook()


@pytest.mark.parametrize("name", WORKSHEETS)
def test_every_field_on_a_sheet_is_declared_there_and_exists_in_the_data(name):
    view = WORKSHEETS[name].find("table/view")
    linked = {link.get("name") for link in view.find("datasources")}
    declared, columns = set(), {}
    for part in view.findall("datasource-dependencies"):
        source = part.get("datasource")
        assert source in linked
        columns[source] = {c.get("name") for c in part.findall("column")}
        assert columns[source] <= {c.get("name") for c in SOURCES[source].findall("column")}
        declared |= {(source, column.strip("[]")) for column in columns[source]}
        for instance in part.findall("column-instance"):
            assert instance.get("column") in columns[source]
            declared.add((source, instance.get("name").strip("[]")))
    used = references(WORKSHEETS[name])
    assert used and used <= declared


def test_formulas_only_use_columns_and_controls_that_exist():
    for file, fields in build.CALCULATED.items():
        for formula, _, _ in fields.values():
            controls = set(re.findall(r"\[Parameters\]\.\[([^\]]+)\]", formula))
            assert controls <= set(build.CONTROLS)
            rest = re.sub(r"\[Parameters\]\.\[[^\]]+\]", "", formula)
            assert set(re.findall(r"\[([^\]]+)\]", rest)) <= set(build.FILES[file])


@pytest.mark.parametrize("name", DASHBOARDS)
def test_a_page_shows_existing_sheets_and_says_that_it_is_simulated(name):
    page = DASHBOARDS[name]
    zones = list(page.iter("zone"))
    assert len({zone.get("id") for zone in zones}) == len(zones)
    assert {zone.get("name") for zone in zones} - {None} <= set(WORKSHEETS)
    assert BANNER in "".join(page.itertext())
    assert "made up" in "".join(page.itertext())
    for zone in zones:
        if zone.get("type-v2") == "paramctrl":
            assert zone.get("param").split(".")[1].strip("[]") in build.CONTROLS
    # A row is as wide as the page, and the rows fill its height.
    rows = [zone for zone in zones if zone.get("param") == "horz"]
    assert all(sum(int(part.get("w")) for part in row.findall("zone")) == 100_000 for row in rows)
    assert 99_900 <= sum(int(row.get("h")) for row in rows) <= 100_000


def test_every_sheet_is_on_a_page():
    shown = {zone.get("name") for page in DASHBOARDS.values() for zone in page.iter("zone")}
    assert set(WORKSHEETS) <= shown


def test_a_control_changes_every_chart_on_its_page():
    """A slicer that one chart ignores would show two different scenarios side by side."""
    for page in DASHBOARDS.values():
        zones = list(page.iter("zone"))
        controls = {z.get("param") for z in zones if z.get("type-v2") == "paramctrl"}
        for zone in zones:
            if zone.get("name") and not zone.get("type-v2"):
                text = {f"[{s}].[{f}]" for s, f in references(WORKSHEETS[zone.get("name")])}
                assert controls <= text, zone.get("name")


def test_colours_mean_the_same_as_in_power_bi():
    health, policy = build.COLOURS["fleet_days"][1], build.COLOURS["policies"][1]
    assert {band: health[band] for band in BANDS} == BANDS
    assert policy == POLICIES == build.COLOURS["policy_days"][1]


# --- The rows -------------------------------------------------------------------------------------

DATES = pd.DataFrame(
    {
        "date_key": [20260101, 20260102],
        "date": pd.to_datetime(["2026-01-01", "2026-01-02"]),
        "simulated_day": [1, 2],
    }
)
BASES = pd.DataFrame(
    {"base_key": ["YYZ"], "city": ["Toronto"], "latitude": [43.7], "longitude": [-79.6]}
)
SCENARIOS = pd.DataFrame(
    {"scenario_key": ["c2-s10", "c3-s10"], "crews_per_base": [2, 3], "shop_days": [10, 10],
     "is_default": [False, True]}
)  # fmt: skip
DAYS = pd.DataFrame(
    {
        "aircraft_id": ["A", "B", "A"],
        "date_key": [20260101, 20260101, 20260102],
        "base_key": ["YYZ"] * 3,
        "status": ["available", "in hangar", "waiting"],
        "flights": [2, 0, 1],
    }
)
HEALTH = pd.DataFrame(
    {
        "aircraft_id": ["A"],
        "date_key": [20260101],
        "health_band": ["act now"],
        "days_p10": [6.04],
        "due_30_days": pd.array([True], dtype="boolean"),
    }
)


def test_fleet_days_keep_every_aircraft_also_without_a_prediction():
    table = data.fleet_days(DAYS, HEALTH, DATES, BASES)
    assert list(table.columns) == list(build.FILES["fleet_days"])
    assert table[["simulated_day", "aircraft"]].values.tolist() == [[1, "A"], [1, "B"], [2, "A"]]
    assert table["health"].tolist() == ["act now", data.NOT_FLYING, data.NOT_FLYING]
    assert table["flying"].tolist() == table["due_30_days"].tolist() == [1, 0, 0]
    assert table["can_fly"].tolist() == [1, 0, 0]
    assert table["date"].tolist() == ["2026-01-01", "2026-01-01", "2026-01-02"]


def test_an_unknown_base_is_an_error_and_not_a_missing_row():
    with pytest.raises(ValueError, match="1 rows"):
        data.fleet_days(DAYS.assign(base_key=["YYZ", "XXX", "YYZ"]), HEALTH, DATES, BASES)


def test_costs_add_up_per_scenario_and_policy():
    by_day = pd.DataFrame(
        {
            "scenario_key": ["c2-s10"] * 4 + ["c3-s10"],
            "policy": ["Optimizer"] * 4 + ["Optimizer"],
            # The days are out of order, and the first day has two bases.
            "date_key": [20260102, 20260101, 20260101, 20260102, 20260101],
            "base_key": ["YYZ", "YYZ", "YOW", "YOW", "YYZ"],
            "cost": [10.0, 1.0, 2.0, 20.0, 7.0],
            "failures": [1, 0, 1, 0, 0],
        }
    )
    table = data.policy_days(by_day, SCENARIOS, DATES)
    assert list(table.columns) == list(build.FILES["policy_days"])
    assert table["crews_per_base"].tolist() == [2, 2, 3]
    assert table["cost_so_far"].tolist() == [3.0, 33.0, 7.0]
    assert table["failures_so_far"].tolist() == [1, 2, 0]


def test_the_real_comparison_fits_the_workbook():
    folder = REPO / "data" / "scenarios"
    if not folder.exists():
        pytest.skip("needs the results of python -m optimizer.scenarios")
    result = pd.read_parquet(folder / "fact_policy_result.parquet")
    keys = sorted(result["scenario_key"].unique())
    scenarios = pd.DataFrame(
        {
            "scenario_key": keys,
            "crews_per_base": [int(key[1]) for key in keys],
            "shop_days": [int(key.split("-s")[1]) for key in keys],
        }
    )
    table = data.policies(result, scenarios)
    assert list(table.columns) == list(build.FILES["policies"])
    assert len(table) == 15 * 3 * 20
    assert set(table["policy"]) == set(POLICIES)
    assert set(table["crews_per_base"]) == set(build.CONTROLS["Crews per base"][1])
    assert set(table["shop_days"]) == set(build.CONTROLS["Days in the shop"][1])


def test_the_workbook_says_which_file_format_it_is_in():
    """Tableau's own files say version 18.1, whatever the app version. With 26.1, Tableau Public
    2026.3 refused to load the workbook (found on 2026-12-16)."""
    text = (REPO / "bi" / "tableau" / "Hangarwise.twb").read_text()
    head = re.search(r"<workbook [^>]*>", text).group(0)
    assert 'version="18.1"' in head and 'original-version="18.1"' in head
    assert re.search(r'source-build="20\d\d\.\d\.\d \(\d{5}\.\d\d\.\d{4}\.\d{4}\)"', head)
    assert 'version="26.1"' not in text


def test_only_format_features_that_tableau_knows_are_declared():
    """An unknown name in the manifest stops Tableau from loading the workbook (found on
    2026-12-16 with the placeholder ManifestByVersion)."""
    root = ET.parse(REPO / "bi" / "tableau" / "Hangarwise.twb").getroot()
    manifest = root.find("document-format-change-manifest")
    declared = {child.tag for child in manifest}
    # Every name in a manifest that Tableau Public 2026.3 wrote itself.
    known = {
        "SheetIdentifierTracking",
        "WindowsPersistSimpleIdentifiers",
        "ObjectModelEncapsulateLegacy",
        "ObjectModelExtractV2",
        "ObjectModelTableType",
        "SchemaViewerObjectModel",
        "MapboxVectorStylesAndLayers",
        "MarkAnimation",
        "AnimationOnByDefault",
        "VConnDownstreamExtractsWithWarnings",
    }
    assert declared <= known
    # Sheets carry ids, so the feature for them has to be declared.
    assert root.find(".//worksheet/simple-id") is not None
    assert "SheetIdentifierTracking" in declared
    # The data sources are in the older format, without an object graph.
    assert root.find(".//object-graph") is None
    assert not {name for name in declared if name.startswith("ObjectModel")}


# --- Extracts: Tableau Public refuses a workbook whose data isn't in Tableau's own format ---------


@pytest.mark.parametrize("file", build.FILES)
def test_every_data_source_reads_an_extract(file):
    """Found on 2026-12-16: "Workbooks saved to Tableau Public must use extracts"."""
    source = SOURCES[f"federated.{file}"]
    found = source.find("extract")
    assert found is not None and found.get("enabled") == "true"
    # The older format's attributes only. Tableau Public 2026.3 refused the newer ones.
    assert set(found.attrib) == {"count", "enabled", "units"}
    connection = found.find("connection")
    assert connection.get("class") == "hyper"
    assert connection.get("dbname") == f"Data/Extracts/{file}.hyper"
    assert (connection.get("schema"), connection.get("tablename")) == ("Extract", "Extract")
    assert found.find("connection/relation").get("table") == "[Extract].[Extract]"
    records = found.findall("connection/metadata-records/metadata-record")
    described = [(r.findtext("remote-name"), r.findtext("local-type")) for r in records]
    assert described == list(build.FILES[file].items())
    assert [int(r.findtext("ordinal")) for r in records] == list(range(len(records)))
    # Tableau's codes for each type. Text and decimals as in a workbook Tableau Public 2026.3 wrote.
    codes = {"string": "129", "real": "5", "integer": "20", "date": "133"}
    assert all(r.findtext("remote-type") == codes[r.findtext("local-type")] for r in records)


def small_tables() -> dict[str, pd.DataFrame]:
    """A few rows for each file, with an empty cell where the real data has them too."""
    tables = {}
    for name, columns in build.FILES.items():
        values = {
            "string": ["a", "b"], "integer": [1, 2], "real": [0.5, float("nan")],
            "date": ["2026-01-01", "2026-03-31"],
        }  # fmt: skip
        tables[name] = pd.DataFrame({c: values[kind] for c, kind in columns.items()})
    return tables


def test_the_package_holds_each_table_as_csv_and_as_an_extract(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "Hangarwise.twbx"
    tables = small_tables()
    build.package(tables, target)
    folder = tmp_path / "unpacked"
    with zipfile.ZipFile(target) as packed:
        packed.extractall(folder)
        inside = set(packed.namelist())
    # Every file the workbook names is in the package.
    named = ET.parse(folder / build.WORKBOOK.name).getroot().findall(".//extract/connection")
    assert {connection.get("dbname") for connection in named} <= inside
    for name, table in tables.items():
        back = extract.read(folder / extract.path(name))
        assert list(back.columns) == list(table.columns)
        for column, kind in build.FILES[name].items():
            got = back.sort_values(column)[column].tolist()
            if kind == "real":
                assert got[0] == 0.5 and pd.isna(got[1])
            elif kind == "date":
                assert [str(day) for day in sorted(got)] == ["2026-01-01", "2026-03-31"]
            else:
                assert sorted(got) == sorted(table[column].tolist())
        assert (folder / f"Data/{name}.csv").exists()
    # Hyper writes no log file into the folder it runs in.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Hangarwise.twbx", "unpacked"]


def test_a_table_with_other_columns_is_refused_before_anything_is_written(tmp_path):
    tables = small_tables()
    tables["policies"] = tables["policies"].rename(columns={"cost": "price"})
    target = tmp_path / "Hangarwise.twbx"
    with pytest.raises(ValueError, match="policies"):
        build.package(tables, target)
    assert not target.exists()


# --- Layout: what Tableau Public 2026.3 showed on 2026-12-16 -------------------------------------


@pytest.mark.parametrize("name", DASHBOARDS)
def test_every_chart_fills_its_box(name):
    """Otherwise Tableau keeps a chart's own size: narrow number cards, a bar chart that scrolls."""
    charts = {z.get("name") for z in DASHBOARDS[name].iter("zone") if z.get("type-v2") is None}
    points = ROOT.findall(f"windows/window[@name='{name}']/viewpoints/viewpoint")
    assert {point.get("name") for point in points} == charts
    assert all(point.find("zoom").get("type") == "entire-view" for point in points)


@pytest.mark.parametrize("name", DASHBOARDS)
def test_rows_keep_their_height_and_the_tallest_takes_the_rest(name):
    """Without fixed sizes Tableau gave the number cards twice their height."""
    rows = DASHBOARDS[name].findall("zones/zone/zone/zone")
    planned = [height for height, _ in build.DASHBOARDS[name]]
    assert len(rows) == len(planned)
    tallest = max(planned)
    for row, height in zip(rows, planned, strict=True):
        if height == tallest:
            assert row.get("is-fixed") is None
        else:
            assert (row.get("is-fixed"), row.get("fixed-size")) == ("true", str(height))
    legends = [z for z in DASHBOARDS[name].iter("zone") if z.get("type-v2") == "color"]
    assert legends and all(legend.get("is-fixed") == "true" for legend in legends)
    # The tallest row still has room: the page is 800 pixels, with a margin of 8 all round.
    assert build.HEIGHT - 16 - sum(h for h in planned if h != tallest) >= 250


@pytest.mark.parametrize("sheet", [s for s in build.SHEETS if s.titles], ids=lambda s: s.name)
def test_an_axis_title_belongs_to_a_field_on_that_axis(sheet):
    rule = WORKSHEETS[sheet.name].find("table/style/style-rule[@element='axis']")
    titles = {f.get("scope"): f for f in rule.findall("format") if f.get("attr") == "title"}
    assert set(titles) == set(sheet.titles)
    for scope, title in titles.items():
        shelf = WORKSHEETS[sheet.name].findtext(f"table/{scope}")
        assert title.get("field") in shelf
        assert title.get("value") == sheet.titles[scope]


def test_the_map_is_dark_the_way_tableau_writes_it():
    """Compared with a workbook Tableau Public 2026.3 saved after switching the map to Dark. The
    format feature for map styles has to be declared too, or Tableau shows the light map."""
    manifest = ROOT.find("document-format-change-manifest")
    assert manifest.find("MapboxVectorStylesAndLayers") is not None
    style = WORKSHEETS["Map"].find("table/style")
    rules = [rule.get("element") for rule in style]
    assert rules[-3:] == ["map-layer", "map", "map-data-layer"]
    base = [(f.get("attr"), f.get("value")) for f in style.find("style-rule[@element='map']")]
    assert base == [("washout", "0.0"), ("map-style", "dark")]
