"""Write the Tableau workbook: two pages of the control room that anyone can open in a browser.

  python -m bi.tableau.build             writes bi/tableau/Hangarwise.twb
  python -m bi.tableau.build --package   also packs it with its data (CSV and Tableau extracts),
                                         as data/bi/Hangarwise.twbx

A workbook is an XML file, and Tableau publishes the rules it has to follow:
https://github.com/tableau/tableau-document-schemas. Written as code it can be reviewed and tested,
like the Power BI report. `--package` needs the files from `python -m bi.export`.
"""

import argparse
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from bi.export import FOLDER
from bi.powerbi.build import CARD_COLOUR, LINE_COLOUR, PAGE_COLOUR, SOFT_TEXT, TEXT
from bi.powerbi.pages import BANDS, BANNER, BLUE, POLICIES
from bi.tableau import extract
from bi.tableau.data import NOT_FLYING, load
from simulator.source import REPO

WORKBOOK = REPO / "bi" / "tableau" / "Hangarwise.twb"
PACKAGE = FOLDER / "Hangarwise.twbx"
# The file format's version, not the app's: Tableau has written 18.1 into every workbook since 2018.
# A newer number makes Tableau treat the file as a format from the future, and it refuses it.
VERSION = "18.1"
# The oldest Tableau release whose published schema this workbook is checked against.
SOURCE_BUILD = "2026.1.0 (20261.26.0101.0000)"
# Names from a workbook saved by Tableau Public 2026.3. A name Tableau doesn't know stops the load.
# MapboxVectorStylesAndLayers: the map style is in the newer format. Without it Tableau read
# "dark" the old way and showed the light map (2026-12-20).
FORMAT_FEATURES = (
    "MapboxVectorStylesAndLayers",
    "SheetIdentifierTracking",
    "WindowsPersistSimpleIdentifiers",
)
WIDTH, HEIGHT = 1200, 800
CREDIT = (
    "Data: NASA C-MAPSS turbofan engine degradation simulation. The fleet, its bases and its"
    " operators are made up."
)

# --- The data: file -> column -> type -------------------------------------------------------------

FILES = {
    "fleet_days": {
        "date": "date",
        "simulated_day": "integer",
        "city": "string",
        "latitude": "real",
        "longitude": "real",
        "aircraft": "string",
        "health": "string",
        "days_left_cautious": "real",
        "flying": "integer",
        "act_now": "integer",
        "due_30_days": "integer",
        "can_fly": "integer",
    },
    "policies": {
        "crews_per_base": "integer",
        "shop_days": "integer",
        "policy": "string",
        "fleet": "integer",
        "failures": "integer",
        "cost": "real",
        "wasted_flights": "integer",
        "availability": "real",
    },
    "policy_days": {
        "crews_per_base": "integer",
        "shop_days": "integer",
        "policy": "string",
        "simulated_day": "integer",
        "cost_so_far": "real",
        "failures_so_far": "integer",
    },
}
FORMATS = {
    ("policies", "failures"): "n#,##0.0",
    ("policies", "cost"): "n#,##0",
    ("policies", "wasted_flights"): "n#,##0",
    ("policies", "availability"): "p0.0%",
    ("policy_days", "cost_so_far"): "n#,##0",
}
# How Tableau describes each type inside an extract: (remote type, how it adds up by default)
EXTRACT_TYPES = {
    "string": (129, "Count"),
    "integer": (20, "Sum"),
    "real": (5, "Sum"),
    "date": (133, "Year"),
}
PLACES = {"latitude": "[Geographical].[Latitude]", "longitude": "[Geographical].[Longitude]"}

# The controls a visitor can change: name -> (value at the start, allowed values)
CONTROLS = {
    "Simulated day": (90, range(1, 91)),
    "Crews per base": (3, [1, 2, 3, 4, 5]),
    "Days in the shop": (10, [5, 10, 20]),
}
_SCENARIO = (
    "[crews_per_base] = [Parameters].[Crews per base]"
    " AND [shop_days] = [Parameters].[Days in the shop]"
)
# Calculated fields: file -> name -> (formula, type, number format)
CALCULATED = {
    "fleet_days": {
        "This evening": ("[simulated_day] = [Parameters].[Simulated day]", "boolean", None),
        "Until this evening": ("[simulated_day] <= [Parameters].[Simulated day]", "boolean", None),
        "Share that can fly": ("SUM([can_fly]) / COUNT([can_fly])", "real", "p0.0%"),
    },
    "policies": {"Chosen scenario": (_SCENARIO, "boolean", None)},
    "policy_days": {"Chosen scenario": (_SCENARIO, "boolean", None)},
}
COLOURS = {
    "fleet_days": ("health", {**BANDS, NOT_FLYING: LINE_COLOUR}),
    "policies": ("policy", POLICIES),
    "policy_days": ("policy", POLICIES),
}

# --- The sheets -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Sheet:
    """One chart. A field is written as "sum:flying", "avg:cost", "city" or a calculated field."""

    name: str
    title: str
    file: str
    mark: str
    rows: list[str] = field(default_factory=list)
    cols: list[str] = field(default_factory=list)
    # Tableau's own names: color, size, text, lod (one mark per value)
    encodings: dict[str, str] = field(default_factory=dict)
    # Keep only rows where these calculated fields are true
    only: list[str] = field(default_factory=list)
    # Leave out one value of a column
    without: tuple[str, str] | None = None
    colour: str = BLUE
    labels: bool = False
    # Where the value axis starts, if not at zero
    axis_start: float | None = None
    # Short axis titles, by shelf ("rows" or "cols"). Tableau's own got cut off ("Share tha...").
    titles: dict[str, str] = field(default_factory=dict)


def _number(name: str, title: str, what: str, only: str) -> Sheet:
    return Sheet(name, title, "fleet_days", "Text", encodings={"text": what}, only=[only])


def _policy(name: str, title: str, column: str) -> Sheet:
    return Sheet(
        name, title, "policies", "Bar", rows=["policy"], cols=[f"avg:{column}"],
        encodings={"color": "policy"}, only=["Chosen scenario"], labels=True,
        titles={"cols": "Average"},
    )  # fmt: skip


SHEETS = [
    _number("Act now", "Act now", "sum:act_now", "This evening"),
    _number("Due", "Due within 30 days", "sum:due_30_days", "This evening"),
    _number("Flying", "Engines flying", "sum:flying", "This evening"),
    _number("Availability", "Could fly, so far", "Share that can fly", "Until this evening"),
    Sheet(
        "Map", "Canadian bases. A bigger circle means more engines due within 30 days",
        "fleet_days", "Circle", rows=["avg:latitude"], cols=["avg:longitude"],
        encodings={"lod": "city", "size": "sum:due_30_days", "text": "city"},
        only=["This evening"], labels=True,
    ),
    Sheet(
        "Health", "Engines per base, by health", "fleet_days", "Bar",
        rows=["city"], cols=["sum:flying"], encodings={"color": "health"},
        only=["This evening"], without=("health", NOT_FLYING), labels=True,
        titles={"cols": "Engines flying"},
    ),
    Sheet(
        "Ability to fly", "Share of aircraft that could fly, per day", "fleet_days", "Line",
        rows=["Share that can fly"], cols=["date"], only=["Until this evening"], axis_start=0.8,
        titles={"rows": "Could fly", "cols": "Simulated date"},
    ),
    _policy("Failures", "Engine failures", "failures"),
    _policy("Cost", "Cost, in made-up units", "cost"),
    _policy("Wasted", "Wasted engine life (flights)", "wasted_flights"),
    _policy("Available", "Aircraft available", "availability"),
    Sheet(
        "Cost over time", "Cost since day 1, for the fleet in the replay", "policy_days", "Line",
        rows=["sum:cost_so_far"], cols=["simulated_day"], encodings={"color": "policy"},
        only=["Chosen scenario"], titles={"rows": "Cost so far", "cols": "Simulated day"},
    ),
]  # fmt: skip

# --- The two pages: rows of (height in pixels, list of (share of the width, what)) ----------------

Text = tuple[str, int, bool, str]


def _text(words: str, size: int = 10, bold: bool = False, colour: str = SOFT_TEXT) -> Text:
    return (words, size, bold, colour)


@dataclass(frozen=True)
class Control:
    name: str
    look: str


@dataclass(frozen=True)
class Legend:
    sheet: str


DASHBOARDS = {
    "Fleet overview": [
        (88, [(60, [_text("Fleet overview", 20, True, TEXT),
                    _text("Which engines need attention, and where?", 11)]),
              (40, Control("Simulated day", "slider"))]),
        (88, [(25, "Act now"), (25, "Due"), (25, "Flying"), (25, "Availability")]),
        (350, [(50, "Map"), (38, "Health"), (12, Legend("Health"))]),
        (224, [(100, "Ability to fly")]),
        (66, [(100, [_text(BANNER, 10, True, TEXT), _text(CREDIT, 9)])]),
    ],
    "Policy comparison": [
        (88, [(60, [_text("Policy comparison", 20, True, TEXT),
                    _text("Does planning with predictions beat a fixed interval?", 11)]),
              (20, Control("Crews per base", "compact")),
              (20, Control("Days in the shop", "compact"))]),
        (240, [(25, "Failures"), (25, "Cost"), (25, "Wasted"), (25, "Available")]),
        (390, [(86, "Cost over time"), (14, Legend("Cost over time"))]),
        (106, [(100, [
            _text(BANNER, 10, True, TEXT),
            _text("Bars: averages over 20 simulated fleets of 240 aircraft, 90 days each. Line: one"
                  " fleet. All three policies were tuned on other engines, for every scenario.", 9),
            _text("The optimizer isn't always the cheapest: with one crew per base, the simple"
                  " threshold rule wins.", 9),
            _text(CREDIT, 9),
        ])]),
    ],
}  # fmt: skip


# --- From the description to XML ------------------------------------------------------------------


def _e(tag: str, attributes: dict | None = None, *children) -> ET.Element:
    """One element. Children can be elements, text, or None for "leave this out"."""
    element = ET.Element(tag, {k: str(v) for k, v in (attributes or {}).items() if v is not None})
    for child in children:
        if isinstance(child, str):
            element.text = child
        elif child is not None:
            element.append(child)
    return element


def _id(name: str) -> ET.Element:
    """Always the same id for the same name, so a rebuild changes nothing in git."""
    return _e("simple-id", {"uuid": "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, name)).upper() + "}"})


def _runs(texts: list[Text]) -> ET.Element:
    runs = []
    for i, (words, size, bold, colour) in enumerate(texts):
        look = {"fontsize": size, "fontcolor": colour, "bold": "true" if bold else None}
        end = "\n" if i < len(texts) - 1 else ""
        runs.append(_e("run", look, words + end))
    return _e("formatted-text", None, *runs)


def _style(**elements: dict[str, str]) -> ET.Element:
    rules = [
        _e("style-rule", {"element": name.replace("_", "-")},
           *[_e("format", {"attr": a.replace("_", "-"), "value": v}) for a, v in looks.items()])
        for name, looks in elements.items()
    ]  # fmt: skip
    return _e("style", None, *rules)


def _source(file: str) -> str:
    return f"federated.{file}"


def _column(file: str, name: str) -> ET.Element:
    """A column of a file, or a calculated field."""
    if name in CALCULATED[file]:
        formula, kind, look = CALCULATED[file][name]
        calculation = _e("calculation", {"class": "tableau", "formula": formula})
    else:
        kind, look, calculation = FILES[file][name], FORMATS.get((file, name)), None
    number = kind in ("integer", "real")
    return _e(
        "column",
        {
            "caption": name if calculation is not None else name.replace("_", " ").capitalize(),
            "datatype": kind,
            "default-format": look,
            "name": f"[{name}]",
            "role": "measure" if number else "dimension",
            "semantic-role": PLACES.get(name),
            "type": "quantitative" if number else "ordinal" if kind == "date" else "nominal",
        },
        calculation,
    )


def _instance(file: str, written: str) -> tuple[str, str, ET.Element]:
    """How a sheet uses a column: added up, averaged, or as it is. Returns (column, name, XML)."""
    how, _, name = written.rpartition(":")
    kind = CALCULATED[file][name][1] if name in CALCULATED[file] else FILES[file][name]
    if how:
        short, derivation, shape = how, how.capitalize(), "quantitative"
    elif name in CALCULATED[file] and kind == "real":
        short, derivation, shape = "usr", "User", "quantitative"
    elif kind in ("string", "boolean"):
        short, derivation, shape = "none", "None", "nominal"
    else:
        # Dates and day numbers on an axis
        short, derivation, shape = "none", "None", "quantitative"
    full = f"[{short}:{name}:{'nk' if shape == 'nominal' else 'qk'}]"
    look = {
        "column": f"[{name}]", "derivation": derivation, "name": full, "pivot": "key",
        "type": shape,
    }  # fmt: skip
    return name, full, _e("column-instance", look)


def _full(file: str, written: str) -> str:
    return f"[{_source(file)}].{_instance(file, written)[1]}"


def _extract(file: str) -> ET.Element:
    """The copy of the data in Tableau's own format, which Tableau Public requires.

    The CSV connection above stays: it says where the rows came from, and anyone can read them.
    Laid out like the extracts Tableau writes itself, one table "Extract" in the schema "Extract".
    """
    records = []
    for i, (name, kind) in enumerate(FILES[file].items()):
        remote, adds_up = EXTRACT_TYPES[kind]
        records.append(
            _e("metadata-record", {"class": "column"},
               _e("remote-name", None, name), _e("remote-type", None, str(remote)),
               _e("local-name", None, f"[{name}]"), _e("parent-name", None, "[Extract]"),
               _e("remote-alias", None, name), _e("ordinal", None, str(i)),
               _e("local-type", None, kind), _e("aggregation", None, adds_up),
               _e("contains-null", None, "true"))
        )  # fmt: skip
    hyper = {
        "access_mode": "readonly", "author-locale": "en_US", "class": "hyper",
        "dbname": extract.path(file), "default-settings": "hyper",
        "schema": extract.TABLE.schema_name.name.unescaped, "sslmode": "",
        "tablename": extract.TABLE.name.unescaped, "username": "tableau_internal_user",
    }  # fmt: skip
    return _e(
        "extract",
        # Only the older format's attributes. Tableau Public 2026.3 refused "object-id" and
        # "user-specific" here (2026-12-16): they belong to the newer format, which this file
        # doesn't declare. Tableau's published schema, which has every format in one, asks for them.
        {"count": -1, "enabled": "true", "units": "records"},
        _e("connection", hyper,
           _e("relation", {"name": "Extract", "table": "[Extract].[Extract]", "type": "table"}),
           _e("metadata-records", None, *records)),
    )  # fmt: skip


def _datasource(file: str) -> ET.Element:
    columns = FILES[file]
    connection = f"textscan.{file}"
    relation = _e(
        "relation",
        {
            "connection": connection, "name": f"{file}.csv", "table": f"[{file}#csv]",
            "type": "table",
        },
        _e(
            "columns",
            {"character-set": "UTF-8", "header": "yes", "locale": "en_US", "separator": ","},
            *[_e("column", {"datatype": kind, "name": name, "ordinal": i})
              for i, (name, kind) in enumerate(columns.items())],
        ),
    )  # fmt: skip
    place = {"class": "textscan", "directory": "Data", "filename": f"{file}.csv", "password": "",
             "server": ""}  # fmt: skip
    coloured, values = COLOURS[file]
    colours = [
        _e("map", {"to": colour}, _e("bucket", None, f'"{v}"')) for v, colour in values.items()
    ]
    encoding = {
        "attr": "color", "field": _instance(file, coloured)[1], "type": "palette",
    }  # fmt: skip
    return _e(
        "datasource",
        {"caption": file, "inline": "true", "name": _source(file), "version": VERSION},
        _e(
            "connection",
            {"class": "federated"},
            _e("named-connections", None,
               _e("named-connection", {"caption": file, "name": connection},
                  _e("connection", place))),
            relation,
        ),
        _e("aliases", {"enabled": "yes"}),
        *[_column(file, name) for name in (*columns, *CALCULATED[file])],
        _instance(file, coloured)[2],
        _extract(file),
        _e("style", None,
           _e("style-rule", {"element": "mark"}, _e("encoding", encoding, *colours))),
    )  # fmt: skip


def _control(name: str) -> ET.Element:
    value, allowed = CONTROLS[name]
    if isinstance(allowed, range):
        choices = _e("range", {"granularity": 1, "max": allowed[-1], "min": allowed[0]})
    else:
        choices = _e("members", None, *[_e("member", {"value": v}) for v in allowed])
    return _e(
        "column",
        {
            "caption": name, "datatype": "integer", "name": f"[{name}]",
            "param-domain-type": "range" if isinstance(allowed, range) else "list",
            "role": "measure", "type": "quantitative", "value": value,
        },
        _e("calculation", {"class": "tableau", "formula": value}),
        choices,
    )  # fmt: skip


def _parameters() -> ET.Element:
    look = {"hasconnection": "false", "inline": "true", "name": "Parameters", "version": VERSION}
    return _e("datasource", look, _e("aliases", {"enabled": "yes"}), *map(_control, CONTROLS))


def _used(sheet: Sheet) -> list[str]:
    """Every field a sheet needs, once, as written in the description."""
    without = [sheet.without[0]] if sheet.without else []
    fields = [*sheet.rows, *sheet.cols, *sheet.encodings.values(), *sheet.only, *without]
    return list(dict.fromkeys(fields))


def _used_controls(sheet: Sheet) -> list[str]:
    formulas = " ".join(CALCULATED[sheet.file][name][0] for name in sheet.only)
    return [name for name in CONTROLS if f"[Parameters].[{name}]" in formulas]


def _needed_columns(sheet: Sheet) -> list[str]:
    """Also the columns inside the formulas. Tableau wants them listed."""
    names = [written.rpartition(":")[2] for written in _used(sheet)]
    for name in list(names):
        formula = CALCULATED[sheet.file].get(name, ("",))[0]
        names += [column for column in FILES[sheet.file] if f"[{column}]" in formula]
    return list(dict.fromkeys(names))


def _filters(sheet: Sheet) -> list[ET.Element]:
    filters = []
    for name in sheet.only:
        level = _instance(sheet.file, name)[1]
        keep = _e("groupfilter", {"function": "member", "level": level, "member": "true"})
        filters.append((name, keep))
    if sheet.without:
        column, value = sheet.without
        level = _instance(sheet.file, column)[1]
        inside = [
            _e("groupfilter", {"function": "level-members", "level": level}),
            _e("groupfilter", {"function": "member", "level": level, "member": f'"{value}"'}),
        ]
        filters.append((column, _e("groupfilter", {"function": "except"}, *inside)))
    return [
        _e("filter", {"class": "categorical", "column": _full(sheet.file, name)}, what)
        for name, what in filters
    ]


# Tableau's optional US census layers, all off, as Tableau lists them next to a background map.
CENSUS_LAYERS = (
    "b01002_001e", "b01002_002e", "b01002_003e", "dp02_0001e", "dp02_0015e",
    "dp03_0027e_plus_dp03_0029e", "dp03_0028e", "dp03_0030e_plus_dp03_0031e", "dp03_0062e",
    "dp03_0088e", "dp04_0001e", "dp04_0046e", "dp04_0047e", "dp04_0089e", "dp05_0001e",
    "dp05_0002e_div_dp05_0003e", "dp05_0032e", "dp05_0033e", "dp05_0034e", "dp05_0039e",
    "dp05_0047e", "dp05_0053e", "dp05_0066e", "dp05_0077e",
)  # fmt: skip


def _dark_map() -> list[ET.Element]:
    """The dark background map, written exactly as Tableau Public 2026.3 saved it after
    Map > Background Maps > Dark (2026-12-16). A "map-style" format on its own was ignored."""
    layers = [_e("format", {"attr": "enabled", "id": layer, "value": "false"})
              for layer in CENSUS_LAYERS]  # fmt: skip
    return [
        _e("style-rule", {"element": "map-layer"}, *layers),
        _e("style-rule", {"element": "map"},
           _e("format", {"attr": "washout", "value": "0.0"}),
           _e("format", {"attr": "map-style", "value": "dark"})),
        _e("style-rule", {"element": "map-data-layer"},
           _e("format", {"attr": "palette", "value": "tableau-map-blue-green-light"}),
           _e("format", {"attr": "geo-area-type", "value": "State"})),
    ]  # fmt: skip


def _worksheet(sheet: Sheet) -> ET.Element:
    source, big = _source(sheet.file), sheet.mark == "Text"
    links = [_e("datasource", {"caption": sheet.file, "name": source})]
    links.append(_e("datasource", {"name": "Parameters"}))
    is_map = sheet.name == "Map"
    filters = _filters(sheet)
    view = _e(
        "view",
        None,
        _e("datasources", None, *links),
        _e("mapsources", None, _e("mapsource", {"name": "Tableau"})) if is_map else None,
        _e("datasource-dependencies", {"datasource": "Parameters"},
           *[_control(name) for name in _used_controls(sheet)]),
        _e("datasource-dependencies", {"datasource": source},
           *[_column(sheet.file, name) for name in _needed_columns(sheet)],
           *[_instance(sheet.file, written)[2] for written in _used(sheet)]),
        *filters,
        _e("slices", None, *[_e("column", None, f.get("column")) for f in filters]),
        _e("aggregation", {"value": "true"}),
    )  # fmt: skip
    style = _style(
        worksheet={"color": SOFT_TEXT, "font_size": "10"},
        table={"background_color": CARD_COLOUR},
        gridline={"stroke_color": LINE_COLOUR, "line_visibility": "on"},
        zeroline={"line_visibility": "off"},
        table_div={"line_visibility": "off"},
        header_div={"line_visibility": "off"},
    )
    if is_map:
        style.extend(_dark_map())
    axis = []
    for scope, words in sheet.titles.items():
        shelf = sheet.rows if scope == "rows" else sheet.cols
        where = {"class": 0, "field": _full(sheet.file, shelf[0]), "scope": scope}
        axis.append(_e("format", {"attr": "title", **where, "value": words}))
    if sheet.axis_start is not None:
        # The end of the axis stays automatic.
        start = {
            "attr": "space", "class": 0, "field": _full(sheet.file, sheet.rows[0]),
            "field-type": "quantitative", "min": sheet.axis_start, "range-type": "fixedmin",
            "scope": "rows", "type": "space",
        }  # fmt: skip
        axis.append(_e("encoding", start))
    if axis:
        style.append(_e("style-rule", {"element": "axis"}, *axis))
    mark = {"mark_color": sheet.colour}
    if sheet.labels or big:
        mark |= {"mark_labels_show": "true", "mark_labels_cull": "true"}
    text = sheet.encodings.get("text")
    label = None
    if big:
        label = _e(
            "customized-label", None, _runs([(f"<{_full(sheet.file, text)}>", 24, True, TEXT)])
        )
    encodings = [_e(k, {"column": _full(sheet.file, v)}) for k, v in sheet.encodings.items()]
    if sheet.labels and not text:
        encodings.append(_e("text", {"column": _full(sheet.file, sheet.cols[0])}))
    pane = _e(
        "pane",
        {"selection-relaxation-option": "selection-relaxation-allow"},
        _e("view", None, _e("breakdown", {"value": "auto"})),
        _e("mark", {"class": sheet.mark}),
        _e("encodings", None, *encodings) if encodings else None,
        label,
        _style(mark=mark, datalabel={"color": TEXT}),
    )
    title = (sheet.title, 10, False, SOFT_TEXT) if big else (sheet.title, 11, True, TEXT)
    return _e(
        "worksheet",
        {"name": sheet.name},
        _e("layout-options", None, _e("title", None, _runs([title]))),
        _e(
            "table",
            None,
            view,
            style,
            _e("panes", None, pane),
            _e("rows", None, " ".join(_full(sheet.file, f) for f in sheet.rows) or None),
            _e("cols", None, " ".join(_full(sheet.file, f) for f in sheet.cols) or None),
        ),
        _id(f"sheet {sheet.name}"),
    )  # fmt: skip


def _zone_style(background: str, margin: int = 4) -> ET.Element:
    looks = {"background-color": background, "border-style": "none", "border-width": 0,
             "margin": margin}  # fmt: skip
    return _e(
        "zone-style", None, *[_e("format", {"attr": a, "value": v}) for a, v in looks.items()]
    )


def _fixed(pixels: int) -> dict:
    """A size Tableau keeps, in pixels along the container: a row's height, a legend's width."""
    return {"fixed-size": pixels, "is-fixed": "true"}


def _dashboard(name: str, page: list) -> ET.Element:
    """Containers in containers: the page is a column of rows, and every row is split in widths.

    Tableau measures a page in units of 1/100,000 of its width and height.
    """
    units = 100_000
    numbers = iter(range(1, 1000))
    total = sum(height for height, _ in page)
    sheets = {sheet.name: sheet for sheet in SHEETS}

    def zone(what, x, y, w, h, pixels) -> ET.Element:
        place = {"h": h, "id": next(numbers), "w": w, "x": x, "y": y}
        if isinstance(what, str):
            return _e("zone", {**place, "name": what}, _zone_style(CARD_COLOUR))
        if isinstance(what, Control):
            look = {
                "mode": what.look,
                "param": f"[Parameters].[{what.name}]",
                "type-v2": "paramctrl",
            }
            return _e("zone", {**place, **look}, _zone_style(CARD_COLOUR))
        if isinstance(what, Legend):
            sheet = sheets[what.sheet]
            look = {"name": sheet.name, "param": _full(sheet.file, sheet.encodings["color"]),
                    "type-v2": "color", **_fixed(pixels)}  # fmt: skip
            return _e("zone", {**place, **look}, _zone_style(CARD_COLOUR))
        return _e("zone", {**place, "type-v2": "text"}, _runs(what), _zone_style(PAGE_COLOUR))

    # The tallest row takes whatever is left. Without fixed sizes Tableau shares the height out by
    # what each chart would like, and the text cards took twice their space (2026-12-16).
    flexible = max(height for height, _ in page)
    rows, top = [], 0
    for height, parts in page:
        h = units * height // total
        fixed = _fixed(height) if height != flexible else {}
        row = _e("zone", {"h": h, "id": next(numbers), "param": "horz", "type-v2": "layout-flow",
                          "w": units, "x": 0, "y": top, **fixed})  # fmt: skip
        left = 0
        for share, what in parts:
            row.append(zone(what, left, top, units * share // 100, h, WIDTH * share // 100))
            left += units * share // 100
        rows.append(row)
        top += h
    everything = {"h": units, "w": units, "x": 0, "y": 0}
    stacked = {"param": "vert", "type-v2": "layout-flow"}
    column = _e("zone", {**everything, "id": next(numbers), **stacked}, *rows)
    root = _e("zone", {**everything, "id": next(numbers), "type-v2": "layout-basic"}, column,
              _zone_style(PAGE_COLOUR, 8))  # fmt: skip
    used = [sheets[w] for _, parts in page for _, w in parts if isinstance(w, str)]
    controls = [w.name for _, parts in page for _, w in parts if isinstance(w, Control)]
    files = list(dict.fromkeys(sheet.file for sheet in used))
    links = [_e("datasource", {"caption": file, "name": _source(file)}) for file in files]
    legends = [w.sheet for _, parts in page for _, w in parts if isinstance(w, Legend)]
    depends = [
        _e("datasource-dependencies", {"datasource": _source(sheets[s].file)},
           _column(sheets[s].file, sheets[s].encodings["color"]),
           _instance(sheets[s].file, sheets[s].encodings["color"])[2])
        for s in legends
    ]  # fmt: skip
    size = {"maxheight": HEIGHT, "maxwidth": WIDTH, "minheight": HEIGHT, "minwidth": WIDTH,
            "sizing-mode": "fixed"}  # fmt: skip
    return _e(
        "dashboard",
        {"name": name},
        _style(table={"background_color": PAGE_COLOUR}, parameter_ctrl={"color": TEXT},
               parameter_ctrl_title={"color": SOFT_TEXT}, legend={"color": TEXT},
               legend_title={"color": SOFT_TEXT}),
        _e("size", size),
        _e("datasources", None, *links, _e("datasource", {"name": "Parameters"})),
        _e("datasource-dependencies", {"datasource": "Parameters"}, *map(_control, controls)),
        *depends,
        _e("zones", None, root),
        _id(f"dashboard {name}"),
    )  # fmt: skip


def _windows() -> ET.Element:
    windows = []
    for i, (name, page) in enumerate(DASHBOARDS.items()):
        # Every chart fills its box. By default Tableau keeps a chart's own size, so the number
        # cards were narrow and the bar chart scrolled (2026-12-16).
        inside = [_e("viewpoint", {"name": w}, _e("zoom", {"type": "entire-view"}))
                  for _, parts in page for _, w in parts if isinstance(w, str)]  # fmt: skip
        look = {"class": "dashboard", "maximized": "true" if i == 0 else None, "name": name}
        windows.append(_e("window", look, _e("viewpoints", None, *inside), _e("active", {"id": -1}),
                          _id(f"window {name}")))  # fmt: skip
    for sheet in SHEETS:
        # Hidden: visitors see the two pages, not the loose charts.
        look = {"class": "worksheet", "hidden": "true", "name": sheet.name}
        windows.append(_e("window", look, _e("cards"), _id(f"window {sheet.name}")))
    return _e("windows", None, *windows)


def workbook() -> str:
    root = _e(
        "workbook",
        {"original-version": VERSION, "source-build": SOURCE_BUILD,
         "source-platform": "win", "version": VERSION},
        # Format features this file uses, by Tableau's own names: ids on sheets and on windows.
        # The data sources are in the older format, which Tableau upgrades by itself.
        _e("document-format-change-manifest", None, *[_e(name) for name in FORMAT_FEATURES]),
        _e("preferences"),
        _e("datasources", None, _parameters(), *[_datasource(file) for file in FILES]),
        # The map service, listed once for the whole workbook as Tableau does itself.
        _e("mapsources", None, _e("mapsource", {"name": "Tableau"})),
        _e("worksheets", None, *[_worksheet(sheet) for sheet in SHEETS]),
        _e("dashboards", None, *[_dashboard(name, page) for name, page in DASHBOARDS.items()]),
        _windows(),
    )  # fmt: skip
    ET.indent(root, "  ")
    return (
        "<?xml version='1.0' encoding='utf-8' ?>\n\n" + ET.tostring(root, encoding="unicode") + "\n"
    )


def package(tables, target=PACKAGE) -> None:
    """The workbook and its data in one file, which is what Tableau Public wants.

    Each table goes in twice: as CSV, which anyone can read, and as Tableau's extract, which is
    what the charts use.
    """
    with tempfile.TemporaryDirectory() as folder:
        # Refuses a table with other columns, before the package is opened.
        extracts = extract.write(tables, FILES, Path(folder))
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as packed:
            packed.writestr(WORKBOOK.name, workbook())
            for name, table in tables.items():
                packed.writestr(f"Data/{name}.csv", table.to_csv(index=False))
                packed.write(extracts[name], extract.path(name))
                print(f"{name:12} {len(table):>7,} rows")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--package", action="store_true")
    arguments = parser.parse_args()
    WORKBOOK.write_text(workbook())
    print(f"wrote {WORKBOOK.relative_to(REPO)}")
    if arguments.package:
        package(load())
        print(f"wrote {PACKAGE.relative_to(REPO)}")


if __name__ == "__main__":
    main()
