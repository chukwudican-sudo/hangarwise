"""The five pages of the report, as a list of visuals with their place, fields and colours.

A field is either a measure ("Failures") or a column ("dim_base[city]"). Sizes are in pixels on a
1280 by 720 page. Colour has a job everywhere: blue is the optimizer or the thing to look at, grey
is the comparison, and red and yellow only ever mean "act now" and "watch".
"""

from dataclasses import dataclass, field

from bi.powerbi.model import HEADLINE

BLUE, LIGHT_GREY, GREY = "#338CED", "#C2C2C2", "#767676"
RED, YELLOW, GREEN = "#DC3C3D", "#FBB315", "#0AAC23"
SENSOR_COLOURS = ["#338CED", "#E76624", "#00A888", "#D28E05", "#E24D8B", "#0AAC23"]
SENSORS = [f"Sensor {n}" for n in (4, 7, 11, 12, 15, 21)]
BANNER = "NASA C-MAPSS simulated engine data. Costs are made up."

POLICIES = {"Optimizer": BLUE, "Threshold rule": LIGHT_GREY, "Fixed interval": GREY}
BANDS = {"act now": RED, "watch": YELLOW, "healthy": GREY}


@dataclass(frozen=True)
class Visual:
    name: str
    kind: str
    # left, top, width, height
    place: tuple[int, int, int, int]
    # role -> fields
    fields: dict[str, list[str]] = field(default_factory=dict)
    title: str = ""
    # column -> value -> colour, or measure -> colour
    colours: dict = field(default_factory=dict)
    # For text boxes: text, size, bold, grey
    text: tuple[str, int, bool, bool] | None = None
    # For slicers: the values that are chosen when the report opens, and how it looks
    chosen: list = field(default_factory=list)
    style: str = ""
    # Order of the rows or bars: (field, ascending)
    sort: tuple[str, bool] | None = None
    legend: bool = False
    labels: bool = False
    # Where the value axis starts, if not at zero
    smallest_axis: float | None = None
    # Show only rows with this value: (column, value)
    only: tuple[str, object] | None = None
    # For tables: a total row. Off where adding up the rows means nothing
    totals: bool = True


@dataclass(frozen=True)
class Page:
    name: str
    title: str
    question: str
    visuals: list[Visual]


def _header(title: str, question: str) -> list[Visual]:
    return [
        # Text boxes have padding inside. Shorter boxes than these cut the text off in Power BI.
        Visual("title", "textbox", (24, 4, 420, 46), text=(title, 18, True, False)),
        Visual("question", "textbox", (24, 50, 560, 34), text=(question, 11, False, True)),
        Visual("banner", "textbox", (24, 688, 700, 32), text=(BANNER, 10, False, True)),
    ]


def _cards(names: list[str], top: int, left: int = 24, width: int = 236, height: int = 84):
    gap = 12
    return [
        Visual(
            f"card{i}", "card", (left + i * (width + gap), top, width, height), {"Values": [name]}
        )
        for i, name in enumerate(names)
    ]


# Slicer height: from the top of the page to the cards. Less, and Power BI hides the day slider.
SH = 80


def _day_slicer(left: int, width: int = 300) -> Visual:
    return Visual(
        "day", "slicer", (left, 12, width, SH), {"Values": ["dim_date[simulated_day]"]},
        title="Up to simulated day", style="Before",
    )  # fmt: skip


def _scenario_slicers(left: int) -> list[Visual]:
    return [
        Visual(
            "crews", "slicer", (left, 12, 150, SH), {"Values": ["dim_scenario[crews_per_base]"]},
            title="Crews per base", chosen=[3], style="Dropdown",
        ),
        Visual(
            "shop", "slicer", (left + 162, 12, 150, SH), {"Values": ["dim_scenario[shop_days]"]},
            title="Days in the shop", chosen=[10], style="Dropdown",
        ),
    ]  # fmt: skip


def overview() -> Page:
    title, question = "Fleet overview", "Which engines need attention, and where?"
    return Page("overview", title, question, [
        *_header(title, question),
        _day_slicer(956),
        *_cards(["Act now", "Due within 30 days", "Engines flying", *HEADLINE], 92, width=143),
        Visual(
            "map", "scatterChart", (24, 188, 600, 300),
            {
                "Category": ["dim_base[city]"],
                "X": ["Longitude"],
                "Y": ["Latitude"],
                "Size": ["Due within 30 days"],
            },
            title="Canadian bases. A bigger circle means more engines due within 30 days",
            colours={"": BLUE}, labels=True,
        ),
        Visual(
            "bands", "barChart", (636, 188, 620, 300),
            {
                "Category": ["dim_base[city]"],
                "Series": ["bi_engine_health[health_band]"],
                "Y": ["Engines flying"],
            },
            title="Engines per base, by health", legend=True, labels=True,
            colours={"bi_engine_health[health_band]": BANDS},
        ),
        Visual(
            "availability", "lineChart", (24, 500, 1232, 184),
            {"Category": ["dim_date[date]"], "Y": ["Availability"]},
            title="Share of aircraft that could fly, per day", colours={"Availability": BLUE},
            smallest_axis=0.8,
        ),
    ])  # fmt: skip


def engine() -> Page:
    title, question = "Engine detail", "How long does this engine have, and why do we think so?"
    ranges = {"P10": BLUE, "P50": LIGHT_GREY, "P90": GREY}
    return Page("engine", title, question, [
        *_header(title, question),
        Visual(
            "aircraft", "slicer", (736, 12, 208, SH), {"Values": ["bi_aircraft[aircraft_id]"]},
            title="Aircraft", chosen=["AC-00001"], style="Dropdown",
        ),
        _day_slicer(956),
        *_cards(["Average days left", "Top reason", "Second reason", "Width of the range"], 92,
                width=299),
        Visual(
            "range", "lineChart", (24, 188, 610, 300),
            {"Category": ["dim_date[date]"], "Y": ["P10", "P50", "P90"]},
            title="Predicted flights left: cautious (P10), middle (P50) and hopeful (P90)",
            colours=ranges, legend=True,
        ),
        Visual(
            "sensors", "lineChart", (646, 188, 610, 300),
            {
                "Category": ["bi_sensor_trend[flight]"],
                "Series": ["bi_sensor_trend[sensor]"],
                "Y": ["Distance from healthy"],
            },
            title="Sensors: distance from a healthy engine (0 is healthy)", legend=True,
            colours={"bi_sensor_trend[sensor]": dict(zip(SENSORS, SENSOR_COLOURS, strict=True))},
        ),
        Visual(
            "history", "tableEx", (24, 500, 1232, 184),
            {"Values": [
                "bi_service_history[event_time]", "bi_service_history[what_happened]",
                "dim_base[city]", "bi_service_history[engine_lifecycle_id]",
                "bi_service_history[flights_done]",
            ]},
            title="Service history", sort=("bi_service_history[event_time]", True),
        ),
    ])  # fmt: skip


def plan() -> Page:
    title = "Maintenance plan"
    question = "Which engines go into the hangar in the next 30 days, and does it fit?"
    return Page("plan", title, question, [
        *_header(title, question),
        *_scenario_slicers(632),
        _day_slicer(956),
        Visual(
            "base", "slicer", (470, 12, 150, SH), {"Values": ["dim_base[city]"]},
            title="Base", chosen=["Toronto"], style="Dropdown",
        ),
        *_cards(
            ["Swaps in the plan", "Swaps in 7 days", "Cost of the plan", "Fewest spares left",
             "Fallback plans"], 92,
        ),
        Visual(
            "gantt", "barChart", (24, 188, 720, 496),
            {
                "Category": ["fact_maintenance_plan[aircraft_id]"],
                "Y": ["Days until start", "Days of work"],
            },
            title="Planned swaps: days from this evening", sort=("Days until start", True),
            # The first part of every bar is only there to push the second part to its start.
            colours={"Days until start": "transparent", "Days of work": BLUE},
        ),
        Visual(
            "crewsused", "columnChart", (756, 188, 500, 242),
            {
                "Category": ["fact_plan_capacity[day]"],
                "Y": ["Crews at work", "Crews planned"],
            },
            title="Crews busy per day", legend=True,
            colours={"Crews at work": GREY, "Crews planned": BLUE},
        ),
        Visual(
            "spares", "columnChart", (756, 442, 500, 242),
            {"Category": ["fact_plan_capacity[day]"], "Y": ["Spares left"]},
            title="Spare engines left on the shelf per day", colours={"Spares left": BLUE},
        ),
    ])  # fmt: skip


def comparison() -> Page:
    title = "Policy comparison"
    question = "Does planning with predictions beat a fixed interval? Change crews and shop days."

    def bars(name: str, measure: str, words: str, left: int) -> Visual:
        return Visual(
            name, "clusteredBarChart", (left, 92, 300, 190),
            {"Category": ["fact_policy_result[policy]"], "Y": [measure]},
            title=words, labels=True, colours={"fact_policy_result[policy]": POLICIES},
            sort=("fact_policy_result[policy]", True),
        )  # fmt: skip

    return Page("comparison", title, question, [
        *_header(title, question),
        *_scenario_slicers(944),
        bars("failures", "Failures per fleet", "Engine failures", 24),
        bars("cost", "Cost per fleet", "Cost, in made-up units", 335),
        bars("wasted", "Wasted flights per fleet", "Flights of engine life thrown away", 646),
        bars("available", "Availability per fleet", "Aircraft available", 957),
        Visual(
            "costline", "lineChart", (24, 294, 600, 390),
            {
                "Category": ["dim_date[simulated_day]"],
                "Series": ["fact_policy_day[policy]"],
                "Y": ["Cost so far"],
            },
            title="Cost since day 1, for the fleet in the replay", legend=True,
            colours={"fact_policy_day[policy]": POLICIES},
        ),
        Visual(
            "table", "tableEx", (636, 294, 621, 390),
            {"Values": [
                "fact_policy_result[policy]", "Cost per fleet", "Spread of cost",
                "Cost vs fixed interval", "Days on the ground per fleet",
            ]},
            title="Averages over 20 simulated fleets of 240 aircraft, 90 days", totals=False,
        ),
    ])  # fmt: skip


def health() -> Page:
    title = "Data health"
    question = "Can today's numbers be trusted?"
    return Page("health", title, question, [
        *_header(title, question),
        _day_slicer(956),
        *_cards(
            ["Times the gate closed", "Checks run", "Checks with a finding", "Late readings",
             "Last refreshed"], 92,
        ),
        Visual(
            "stops", "tableEx", (24, 188, 760, 130),
            {"Values": ["dim_date[date]", "bi_pipeline_day[why]", "bi_pipeline_day[corrected]"]},
            title="Days on which bad data stopped the pipeline, until a corrected file arrived",
            only=("bi_pipeline_day[gate_closed]", True),
        ),
        Visual(
            "score", "tableEx", (796, 188, 460, 300),
            {"Values": ["bi_fault_score[kind]", "bi_fault_score[what]", "Handled right",
                        "Injected"]},
            title="Quality test: problems put in on purpose, and how many were handled right",
            totals=False,
        ),
        Visual(
            "findings", "columnChart", (24, 330, 760, 354),
            {
                "Category": ["dim_date[date]"],
                "Series": ["bi_quality[severity]"],
                "Y": ["Checks with a finding"],
            },
            title="Checks that found something, per day", legend=True,
            colours={"bi_quality[severity]": {"quarantine": BLUE, "warn": GREY, "stop": RED}},
        ),
        Visual(
            "checks", "tableEx", (796, 500, 460, 184),
            {"Values": ["bi_quality[check_title]", "bi_quality[severity]", "Checks run",
                        "Checks with a finding"]},
            title="All checks", sort=("Checks with a finding", False),
        ),
    ])  # fmt: skip


PAGES = [overview(), engine(), plan(), comparison(), health()]
