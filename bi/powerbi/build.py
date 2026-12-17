"""Write the Power BI report as a project: text files that Power BI Desktop opens like any report.

  python -m bi.powerbi.build            writes bi/powerbi/Hangarwise.pbip and its two folders
  python -m bi.powerbi.build --local    the same into data/bi/powerbi/, with the real workspace
                                        address filled in, ready to copy to the Windows PC

Why not by hand: Power BI Desktop only runs on Windows, and a report made by clicking can't be
reviewed or tested. Here the model and the pages are one description (model.py and pages.py), and
tests check that every field a page uses really exists.

The address of the Databricks workspace is never written into the repo. Without --local, it is a
placeholder that Power BI asks for.
"""

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path

from bi.powerbi.model import HIDDEN, MEASURES, RELATIONSHIPS, SORT_BY, TABLES
from bi.powerbi.pages import BLUE, PAGES, Page, Visual
from pipelines.workspace import owner_client, read_env
from simulator.config import load_config
from simulator.source import REPO

NAME = "Hangarwise"
HERE = REPO / "bi" / "powerbi"
LOCAL = REPO / "data" / "bi" / "powerbi"
SCHEMAS = "https://developer.microsoft.com/json-schemas/fabric"
# The workspace address and warehouse in the repo. Power BI asks for the real ones.
PLACEHOLDERS = ("your-workspace.cloud.databricks.com", "/sql/1.0/warehouses/your-warehouse")
WIDTH, HEIGHT = 1280, 720
PAGE_COLOUR, CARD_COLOUR, LINE_COLOUR = "#0B0B0B", "#191919", "#303030"
TEXT, SOFT_TEXT = "#EFEFEF", "#9C9C9C"

TYPES = {
    "i": ("int64", "0"),
    "f": ("double", None),
    "s": ("string", None),
    "b": ("boolean", None),
    "d": ("dateTime", "yyyy-mm-dd"),
    "t": ("dateTime", "yyyy-mm-dd hh:nn"),
}
# Power BI refuses a table called "Measures": it is a reserved name.
MEASURE_TABLE = "Metrics"


# --- The data model, in Microsoft's model language (TMDL) -----------------------------------------


def _quoted(name: str) -> str:
    return name if re.fullmatch(r"\w+", name) else f"'{name}'"


def _block(text: str, tabs: int) -> str:
    return "\n".join("\t" * tabs + line for line in text.split("\n"))


def table_file(name: str) -> str:
    lines = [f"table {name}", ""]
    for column, kind in TABLES[name].items():
        type_, format_ = TYPES[kind]
        lines += [f"\tcolumn {column}", f"\t\tdataType: {type_}"]
        if column in HIDDEN:
            lines.append("\t\tisHidden")
        if format_:
            lines.append(f"\t\tformatString: {format_}")
        # Numbers are only ever added up by a measure, never by accident.
        lines += ["\t\tsummarizeBy: none", f"\t\tsourceColumn: {column}"]
        if by := SORT_BY.get((name, column)):
            lines.append(f"\t\tsortByColumn: {by}")
        lines.append("")
    chosen = ", ".join(f'"{column}"' for column in TABLES[name])
    steps = [f'Rows = ReadTable("{name}")', f"Chosen = Table.SelectColumns(Rows, {{{chosen}}})"]
    last = "Chosen"
    if name == "dim_date":
        # Gold's calendar also covers the flights before day 1 and room for plans after the last
        # day. No page shows those, and with them the day slider would start on an empty day.
        days = load_config().days
        steps.append(
            "Simulated = Table.SelectRows(Chosen,"
            f" each [simulated_day] >= 1 and [simulated_day] <= {days})"
        )
        last = "Simulated"
    body = "let\n    " + ",\n    ".join(steps) + f"\nin\n    {last}"
    lines += [f"\tpartition {name} = m", "\t\tmode: import", "\t\tsource =", _block(body, 4), ""]
    return "\n".join(lines)


def measures_file() -> str:
    lines = [f"table {MEASURE_TABLE}", ""]
    for measure in MEASURES:
        lines += [f"\t/// {measure.about}", f"\tmeasure {_quoted(measure.name)} ="]
        lines.append(_block(measure.dax, 3))
        if measure.format:
            lines.append(f"\t\tformatString: {measure.format}")
        lines.append("")
    lines += [
        "\tcolumn Empty",
        "\t\tdataType: string",
        "\t\tisHidden",
        "\t\tsummarizeBy: none",
        "\t\tsourceColumn: Empty",
        "",
        f"\tpartition {MEASURE_TABLE} = m",
        "\t\tmode: import",
        "\t\tsource =",
        _block("let\n    Rows = #table(type table [Empty = text], {})\nin\n    Rows", 4),
        "",
    ]
    return "\n".join(lines)


READ_TABLE = """(name as text) as table =>
let
    FromDatabricks = () =>
        let
            Catalogs = Databricks.Catalogs(Workspace, Warehouse, [Catalog = null, Database = null]),
            Catalog = Catalogs{[Name = "assetiq", Kind = "Database"]}[Data],
            Schema = Catalog{[Name = "dev_gold", Kind = "Schema"]}[Data],
            Found = Table.SelectRows(Schema, each [Name] = name)
        in
            Found{0}[Data],
    FromFiles = () => Parquet.Document(File.Contents(Folder & "\\" & name & ".parquet")),
    Rows = if ReadFrom = "Databricks" then FromDatabricks() else FromFiles()
in
    Rows"""


def expressions_file(workspace: str, warehouse: str) -> str:
    """The settings that can be changed in Power BI under "Edit parameters"."""

    def parameter(name: str, value: str, about: str, choices: str = "") -> str:
        meta = f'IsParameterQuery=true, {choices}Type="Text", IsParameterQueryRequired=true'
        return f'/// {about}\nexpression {name} = "{value}" meta [{meta}]\n'

    choices = 'List={"Databricks", "Files"}, DefaultValue="Databricks", '
    return "\n".join(
        [
            parameter("ReadFrom", "Databricks", "Databricks, or the exported files", choices),
            parameter("Workspace", workspace, "Address of the Databricks workspace"),
            parameter("Warehouse", warehouse, "HTTP path of the SQL warehouse"),
            parameter("Folder", r"C:\Hangarwise\data", "Where the exported files are, for Files"),
            "/// Reads one gold table, from Databricks or from the exported files",
            "expression ReadTable =",
            _block(READ_TABLE, 2),
            "",
        ]
    )


def write_model(folder: Path, workspace: str, warehouse: str) -> None:
    definition = folder / "definition"
    (definition / "tables").mkdir(parents=True)
    _json(
        folder / "definition.pbism",
        {
            "$schema": f"{SCHEMAS}/item/semanticModel/definitionProperties/1.0.0/schema.json",
            "version": "4.2",
            "settings": {},
        },
    )
    (definition / "database.tmdl").write_text("database\n\tcompatibilityLevel: 1600\n")
    references = "\n".join(f"ref table {name}" for name in [MEASURE_TABLE, *TABLES])
    (definition / "model.tmdl").write_text(
        "model Model\n"
        "\tculture: en-US\n"
        "\tdefaultPowerBIDataSourceVersion: powerBI_V3\n"
        "\tsourceQueryCulture: en-US\n\n"
        # No hidden date tables: dim_date is the only calendar.
        "annotation __PBI_TimeIntelligenceEnabled = 0\n\n"
        f"{references}\n"
    )
    (definition / "expressions.tmdl").write_text(expressions_file(workspace, warehouse))
    (definition / "relationships.tmdl").write_text(
        "\n".join(
            f"relationship {table}_{key}\n\tfromColumn: {table}.{key}\n\ttoColumn: {other}.{key}\n"
            for table, key, other in RELATIONSHIPS
        )
    )
    for name in TABLES:
        (definition / "tables" / f"{name}.tmdl").write_text(table_file(name))
    (definition / "tables" / f"{MEASURE_TABLE}.tmdl").write_text(measures_file())


# --- The pages (PBIR) -----------------------------------------------------------------------------


def split(name: str) -> tuple[str, str] | None:
    """ "dim_base[city]" -> ("dim_base", "city"). None for a measure."""
    found = re.fullmatch(r"(\w+)\[(\w+)\]", name)
    return (found[1], found[2]) if found else None


def expression(name: str, source: str = "Entity", alias: str | None = None) -> dict:
    column = split(name)
    entity, prop = column or (MEASURE_TABLE, name)
    reference = {"Expression": {"SourceRef": {source: alias or entity}}, "Property": prop}
    return {"Column" if column else "Measure": reference}


def reference_of(name: str) -> str:
    entity, prop = split(name) or (MEASURE_TABLE, name)
    return f"{entity}.{prop}"


def literal(value) -> dict:
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = f"{value}L"
    elif isinstance(value, float):
        text = f"{value}D"
    else:
        text = "'" + str(value).replace("'", "''") + "'"
    return {"Literal": {"Value": text}}


def value(thing) -> dict:
    return {"expr": literal(thing)}


def colour(hex_: str) -> dict:
    return {"solid": {"color": value(hex_)}}


def is_one_of(column: str, values: list) -> dict:
    """A filter: this column is one of these values."""
    entity, _ = split(column)
    inside = {
        "Expressions": [expression(column, "Source", "t")],
        "Values": [[literal(v)] for v in values],
    }
    return {
        "Version": 2,
        "From": [{"Name": "t", "Entity": entity, "Type": 0}],
        "Where": [{"Condition": {"In": inside}}],
    }


NICE = {
    "city": "Base", "event_time": "When", "what_happened": "What happened", "day": "Day",
    "engine_lifecycle_id": "Engine", "flights_done": "Flights", "policy": "Policy",
    "why": "What was wrong", "corrected": "Corrected", "kind": "Test", "what": "What",
    "check_title": "Check", "severity": "Severity", "aircraft_id": "Aircraft", "date": "Date",
    "health_band": "Health", "sensor": "Sensor", "flight": "Flight", "simulated_day": "Day",
    "crews_per_base": "Crews per base", "shop_days": "Days in the shop",
}  # fmt: skip


def projection(name: str) -> dict:
    column = split(name)
    made = {
        "field": expression(name),
        "queryRef": reference_of(name),
        "nativeQueryRef": column[1] if column else name,
    }
    if column:
        made["displayName"] = NICE[column[1]]
    return made


def _colours(visual: Visual) -> list[dict]:
    """Colours belong to a thing, not to a position. So a filter never repaints what is left."""
    made = []
    for name, choice in visual.colours.items():
        if isinstance(choice, dict):
            for item, hex_ in choice.items():
                same = {
                    "ComparisonKind": 0,
                    "Left": expression(name),
                    "Right": literal(item),
                }
                selector = {"data": [{"scopeId": {"Comparison": same}}]}
                made.append({"properties": {"fill": colour(hex_)}, "selector": selector})
        elif choice == "transparent":
            made.append(
                {
                    "properties": {"fill": colour(CARD_COLOUR)},
                    "selector": {"metadata": reference_of(name)},
                }
            )
        elif name:
            made.append(
                {
                    "properties": {"fill": colour(choice)},
                    "selector": {"metadata": reference_of(name)},
                }
            )
        else:
            made.append({"properties": {"defaultColor": colour(choice)}})
    return made


def _objects(visual: Visual) -> dict:
    """How a visual looks, beyond what the theme already says."""
    if visual.kind == "textbox":
        words, size, bold, soft = visual.text
        style = {"fontSize": f"{size}pt", "color": SOFT_TEXT if soft else TEXT}
        if bold:
            style["fontWeight"] = "bold"
        run = {"value": words, "textStyle": style}
        return {"general": [{"properties": {"paragraphs": [{"textRuns": [run]}]}}]}
    if visual.kind == "slicer":
        objects = {
            "data": [{"properties": {"mode": value(visual.style)}}],
            # The container already has a title, so the slicer's own header would repeat it.
            "header": [{"properties": {"show": value(False)}}],
        }
        if visual.style == "Dropdown":
            objects["selection"] = [{"properties": {"singleSelect": value(True)}}]
        if visual.chosen:
            (column,) = visual.fields["Values"]
            chosen = {"filter": is_one_of(column, visual.chosen)}
            objects["general"] = [{"properties": {"filter": chosen}}]
        return objects
    objects = {}
    if visual.colours:
        objects["dataPoint"] = _colours(visual)
    if visual.kind.endswith("Chart"):
        objects["legend"] = [{"properties": {"show": value(visual.legend)}}]
        shown = "categoryLabels" if visual.kind == "scatterChart" else "labels"
        objects[shown] = [{"properties": {"show": value(visual.labels)}}]
    if visual.kind == "tableEx" and not visual.totals:
        objects["total"] = [{"properties": {"totals": value(False)}}]
    if visual.kind == "clusteredBarChart":
        # Up to 40% of the width for the names, so "Fixed interval" isn't cut off.
        objects["categoryAxis"] = [{"properties": {"maxMarginFactor": value(40)}}]
    if visual.smallest_axis is not None:
        objects["valueAxis"] = [{"properties": {"start": value(visual.smallest_axis)}}]
    if visual.name == "map":
        # Nobody needs to read longitudes. The circles are in the right place, and that is enough.
        hidden = {"show": value(False), "gridlineShow": value(False)}
        objects["categoryAxis"] = [
            {"properties": {**hidden, "start": value(-132.0), "end": value(-55.0)}}
        ]
        objects["valueAxis"] = [
            {"properties": {**hidden, "start": value(40.0), "end": value(57.0)}}
        ]
        # Smaller circles, so that bases close together don't hide each other's names.
        objects["bubbles"] = [{"properties": {"bubbleSize": value(-15)}}]
    return objects


def visual_file(visual: Visual, order: int) -> dict:
    left, top, width, height = visual.place
    inner = {"visualType": visual.kind}
    if visual.fields:
        inner["query"] = {
            "queryState": {
                role: {"projections": [projection(name) for name in names]}
                for role, names in visual.fields.items()
            }
        }
        if visual.sort:
            name, up = visual.sort
            inner["query"]["sortDefinition"] = {
                "sort": [
                    {
                        "field": expression(name),
                        "direction": "Ascending" if up else "Descending",
                    }
                ]
            }
    if objects := _objects(visual):
        inner["objects"] = objects
    title = {"show": value(bool(visual.title))}
    if visual.title:
        title["text"] = value(visual.title)
    inner["visualContainerObjects"] = {"title": [{"properties": title}]}
    if visual.kind == "textbox":
        inner["visualContainerObjects"]["background"] = [{"properties": {"show": value(False)}}]
    inner["drillFilterOtherVisuals"] = True
    made = {
        "$schema": f"{SCHEMAS}/item/report/definition/visualContainer/2.8.0/schema.json",
        "name": visual.name,
        "position": {
            "x": left,
            "y": top,
            "z": order * 1000,
            "width": width,
            "height": height,
            "tabOrder": order * 1000,
        },
        "visual": inner,
    }
    if visual.only:
        column, wanted = visual.only
        made["filterConfig"] = {
            "filters": [
                {
                    "name": "only" + hashlib.sha256(column.encode()).hexdigest()[:12],
                    "field": expression(column),
                    "type": "Categorical",
                    "filter": is_one_of(column, [wanted]),
                }
            ]
        }
    return made


def theme() -> dict:
    """Dark, with one accent colour. Colours that carry meaning are set on the visuals."""
    rest = ["#C2C2C2", "#767676", "#E76624", "#00A888", "#D28E05", "#E24D8B", "#0AAC23"]
    box = {
        "background": [
            {"show": True, "color": {"solid": {"color": CARD_COLOUR}}, "transparency": 0}
        ],
        "border": [{"show": True, "color": {"solid": {"color": LINE_COLOUR}}, "radius": 6}],
        "title": [{"fontColor": {"solid": {"color": SOFT_TEXT}}, "fontSize": 10}],
        "visualHeader": [{"show": False}],
    }
    axis = {
        "labelColor": {"solid": {"color": SOFT_TEXT}},
        "gridlineColor": {"solid": {"color": LINE_COLOUR}},
        "showAxisTitle": False,
    }
    return {
        "name": f"{NAME} dark",
        "dataColors": [BLUE, *rest],
        "background": CARD_COLOUR,
        "foreground": TEXT,
        "tableAccent": BLUE,
        "visualStyles": {
            "*": {"*": {**box, "categoryAxis": [axis], "valueAxis": [axis]}},
            "page": {"*": {"background": [{"color": {"solid": {"color": PAGE_COLOUR}},
                                           "transparency": 0}]}},
            "card": {"*": {
                # Display units 1 means none: 40,768 and not 41K, so it can be checked exactly.
                "labels": [{"color": {"solid": {"color": TEXT}}, "fontSize": 22,
                            "labelDisplayUnits": 1}],
                "categoryLabels": [{"color": {"solid": {"color": SOFT_TEXT}}, "fontSize": 10}],
            }},
            "lineChart": {"*": {"lineStyles": [{"strokeWidth": 2, "showMarker": False}]}},
            # Without these, slicer values are dark grey on black.
            "slicer": {"*": {
                "items": [{"fontColor": {"solid": {"color": TEXT}},
                           "background": {"solid": {"color": CARD_COLOUR}}}],
                "numericInputStyle": [{"fontColor": {"solid": {"color": TEXT}},
                                       "background": {"solid": {"color": LINE_COLOUR}}}],
                "slider": [{"show": True, "color": {"solid": {"color": BLUE}}}],
            }},
        },
    }  # fmt: skip


def write_report(folder: Path) -> None:
    definition, theme_name = folder / "definition", f"{NAME}Dark.json"
    (definition / "pages").mkdir(parents=True)
    report = f"{SCHEMAS}/item/report"
    _json(
        folder / "definition.pbir",
        {
            "$schema": f"{report}/definitionProperties/2.0.0/schema.json",
            "version": "4.0",
            "datasetReference": {"byPath": {"path": f"../{NAME}.SemanticModel"}},
        },
    )
    _json(
        definition / "version.json",
        {
            "$schema": f"{report}/definition/versionMetadata/1.0.0/schema.json",
            "version": "2.0.0",
        },
    )
    _json(
        definition / "report.json",
        {
            "$schema": f"{report}/definition/report/3.1.0/schema.json",
            "themeCollection": {
                "customTheme": {
                    "name": theme_name,
                    "reportVersionAtImport": {
                        "visual": "2.8.0",
                        "report": "3.1.0",
                        "page": "2.1.0",
                    },
                    "type": "RegisteredResources",
                }
            },
            "resourcePackages": [
                {
                    "name": "RegisteredResources",
                    "type": "RegisteredResources",
                    "items": [{"name": theme_name, "path": theme_name, "type": "CustomTheme"}],
                }
            ],
        },
    )
    resources = folder / "StaticResources" / "RegisteredResources"
    resources.mkdir(parents=True)
    _json(resources / theme_name, theme())
    _json(
        definition / "pages" / "pages.json",
        {
            "$schema": f"{report}/definition/pagesMetadata/1.0.0/schema.json",
            "pageOrder": [page.name for page in PAGES],
            "activePageName": PAGES[0].name,
        },
    )
    for page in PAGES:
        write_page(definition / "pages" / page.name, page)


def write_page(folder: Path, page: Page) -> None:
    folder.mkdir()
    _json(
        folder / "page.json",
        {
            "$schema": f"{SCHEMAS}/item/report/definition/page/2.1.0/schema.json",
            "name": page.name,
            "displayName": page.title,
            "displayOption": "FitToPage",
            "height": HEIGHT,
            "width": WIDTH,
        },
    )
    for order, visual in enumerate(page.visuals):
        place = folder / "visuals" / visual.name
        place.mkdir(parents=True)
        _json(place / "visual.json", visual_file(visual, order))


def _json(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, indent=2) + "\n")


def build(folder: Path, workspace: str, warehouse: str) -> None:
    """Write the whole project. What an older run made is replaced."""
    for part in ("SemanticModel", "Report"):
        shutil.rmtree(folder / f"{NAME}.{part}", ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    _json(
        folder / f"{NAME}.pbip",
        {
            "$schema": f"{SCHEMAS}/pbip/pbipProperties/1.0.0/schema.json",
            "version": "1.0",
            "artifacts": [{"report": {"path": f"{NAME}.Report"}}],
            "settings": {"enableAutoRecovery": True},
        },
    )
    write_model(folder / f"{NAME}.SemanticModel", workspace, warehouse)
    write_report(folder / f"{NAME}.Report")


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the Power BI project")
    parser.add_argument("--local", action="store_true", help="with the real workspace address")
    args = parser.parse_args()
    if args.local:
        client = owner_client(read_env())
        warehouse = next(iter(client.warehouses.list())).id
        host = client.config.host.removeprefix("https://").rstrip("/")
        build(LOCAL, host, f"/sql/1.0/warehouses/{warehouse}")
        print(f"wrote {LOCAL.relative_to(REPO)}")
    else:
        build(HERE, *PLACEHOLDERS)
        print(f"wrote {(HERE / NAME).relative_to(REPO)}.pbip")


if __name__ == "__main__":
    main()
