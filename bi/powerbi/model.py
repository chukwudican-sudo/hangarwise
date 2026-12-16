"""The data model behind the Power BI report: tables, relationships and measures.

One description, used to write the model files, to write the pages, and to check both. Table and
column names are the ones in gold, see docs/contracts/dashboards.md.
"""

from dataclasses import dataclass

# Column types: i = whole number, f = number, s = text, b = yes/no, d = date, t = date and time
TABLES: dict[str, dict[str, str]] = {
    "dim_date": {
        "date_key": "i",
        "date": "d",
        "simulated_day": "i",
        "week": "i",
        "month_name": "s",
    },
    "dim_base": {
        "base_key": "s",
        "city": "s",
        "latitude": "f",
        "longitude": "f",
        "engine_model": "s",
    },
    "dim_scenario": {
        "scenario_key": "s",
        "crews_per_base": "i",
        "shop_days": "i",
        "is_default": "b",
    },
    "bi_aircraft": {
        "aircraft_id": "s",
        "tail_number": "s",
        "operator": "s",
        "engine_model": "s",
    },
    "fact_aircraft_day": {
        "aircraft_id": "s",
        "date_key": "i",
        "base_key": "s",
        "status": "s",
        "flights": "i",
    },
    "bi_flight_day": {
        "date_key": "i",
        "base_key": "s",
        "flights": "i",
        "late_readings": "i",
    },
    "bi_engine_health": {
        "date_key": "i",
        "base_key": "s",
        "aircraft_id": "s",
        "engine_lifecycle_id": "s",
        "flights_done": "i",
        "rul_p10": "f",
        "rul_p50": "f",
        "rul_p90": "f",
        "range_width": "f",
        "days_p10": "f",
        "health_band": "s",
        "band_order": "i",
        "due_7_days": "b",
        "due_30_days": "b",
        "reason_1": "s",
        "reason_2": "s",
        "reason_3": "s",
        "model_version": "i",
    },
    "bi_sensor_trend": {
        "engine_lifecycle_id": "s",
        "aircraft_id": "s",
        "date_key": "i",
        "flight": "i",
        "sensor": "s",
        "distance": "f",
    },
    "bi_service_history": {
        "event_id": "s",
        "date_key": "i",
        "base_key": "s",
        "aircraft_id": "s",
        "engine_lifecycle_id": "s",
        "event_time": "t",
        "what_happened": "s",
        "flights_done": "i",
    },
    "fact_maintenance_plan": {
        "date_key": "i",
        "scenario_key": "s",
        "aircraft_id": "s",
        "base_key": "s",
        "start_date": "d",
        "end_date": "d",
        "rul_p10": "f",
        "rul_p50": "f",
        "chance_of_failure": "f",
        "cost": "f",
    },
    "fact_plan_capacity": {
        "date_key": "i",
        "scenario_key": "s",
        "base_key": "s",
        "day": "d",
        "room": "i",
        "busy": "i",
        "planned": "i",
        "spares_left": "i",
    },
    "kpi_plan_daily": {
        "date_key": "i",
        "scenario_key": "s",
        "base_key": "s",
        "status": "s",
        "is_fallback": "b",
        "swaps": "i",
        "swaps_7_days": "i",
        "expected_cost": "f",
        "shortfall": "s",
    },
    "fact_policy_result": {
        "scenario_key": "s",
        "policy": "s",
        "seed": "i",
        "failures": "f",
        "downtime": "f",
        "wasted_life": "f",
        "swaps": "f",
        "availability": "f",
        "cost": "f",
        "settings": "s",
    },
    "fact_policy_day": {
        "scenario_key": "s",
        "policy": "s",
        "date_key": "i",
        "base_key": "s",
        "aircraft": "i",
        "available": "i",
        "failures": "i",
        "swaps": "i",
        "cost": "f",
    },
    "bi_quality": {
        "date_key": "i",
        "base_key": "s",
        "scope": "s",
        "check_title": "s",
        "severity": "s",
        "passed": "b",
        "rows_checked": "i",
        "rows_affected": "i",
    },
    "bi_pipeline_day": {
        "date_key": "i",
        "processed_at": "t",
        "predicted_at": "t",
        "planned_at": "t",
        "gate_closed": "b",
        "corrected": "b",
        "why": "s",
    },
    "bi_fault_score": {"kind": "s", "what": "s", "good": "i", "total": "i"},
}

# fact column -> dimension column. Every relationship goes one way: the dimension filters the fact.
_KEYS = {
    "date_key": "dim_date",
    "base_key": "dim_base",
    "scenario_key": "dim_scenario",
    "aircraft_id": "bi_aircraft",
}
RELATIONSHIPS = [
    (table, key, dimension)
    for table, columns in TABLES.items()
    for key, dimension in _KEYS.items()
    if key in columns and table != dimension
]
# Columns that only exist to connect tables or to sort. Hidden, so nobody drags them into a chart.
HIDDEN = {"date_key", "base_key", "scenario_key", "band_order", "event_id"}
SORT_BY = {("bi_engine_health", "health_band"): "band_order"}


@dataclass(frozen=True)
class Measure:
    name: str
    dax: str
    format: str
    about: str


def _policy(name: str, column: str, format_: str, about: str) -> Measure:
    """Average over the simulated fleets. One scenario at a time, or the numbers would mix."""
    return Measure(name, f"AVERAGE ( fact_policy_result[{column}] )", format_, about)


_LAST_DAY = "VAR LastDay = MAX ( dim_date[date_key] )\nRETURN\n"


def _tonight(expression: str) -> str:
    """As it was on the last evening of the chosen period."""
    return (
        _LAST_DAY + f"    CALCULATE ( {expression}, REMOVEFILTERS ( dim_date ),"
        " dim_date[date_key] = LastDay )"
    )


WHOLE, ONE, PERCENT, PERCENT_2 = "#,0", "#,0.0", "0.0%", "0.00%"
MEASURES = [
    # The five headline numbers. They must equal gold.kpi_headline, see docs/contracts/dashboards.md
    Measure(
        "Availability",
        "DIVIDE (\n"
        "    CALCULATE ( COUNTROWS ( fact_aircraft_day ),"
        ' fact_aircraft_day[status] = "available" ),\n'
        "    COUNTROWS ( fact_aircraft_day )\n)",
        PERCENT_2,
        "Share of aircraft-days on which the aircraft could fly",
    ),
    Measure(
        "Failures",
        "CALCULATE (\n    COUNTROWS ( bi_service_history ),\n"
        '    bi_service_history[what_happened] = "Engine failed"\n) + 0',
        WHOLE,
        "Engines that failed before they were swapped",
    ),
    Measure(
        "Planned swaps",
        "CALCULATE (\n    COUNTROWS ( bi_service_history ),\n"
        '    bi_service_history[what_happened] = "Planned swap started"\n) + 0',
        WHOLE,
        "Swaps started on schedule",
    ),
    Measure("Flights", "SUM ( bi_flight_day[flights] )", WHOLE, "Flights in the chosen period"),
    Measure(
        "Late readings",
        "DIVIDE ( SUM ( bi_flight_day[late_readings] ), SUM ( bi_flight_day[flights] ) )",
        PERCENT_2,
        "Share of readings that arrived more than an hour and a minute after the flight",
    ),
    # Fleet overview, on the last evening of the chosen period
    Measure("Day", "MAX ( dim_date[simulated_day] )", "0", "Last simulated day of the period"),
    Measure(
        "Engines flying",
        _tonight("COUNTROWS ( bi_engine_health )"),
        WHOLE,
        "Engines with a prediction on the last evening",
    ),
    Measure(
        "Act now",
        _tonight(
            "CALCULATE ( COUNTROWS ( bi_engine_health ),"
            ' bi_engine_health[health_band] = "act now" )'
        )
        + " + 0",
        WHOLE,
        "Engines whose cautious estimate is at most 7 days",
    ),
    Measure(
        "Due within 30 days",
        _tonight(
            "CALCULATE ( COUNTROWS ( bi_engine_health ), bi_engine_health[due_30_days] = TRUE () )"
        )
        + " + 0",
        WHOLE,
        "Engines whose cautious estimate is at most 30 days",
    ),
    Measure(
        "Average days left",
        _tonight("AVERAGE ( bi_engine_health[days_p10] )"),
        ONE,
        "Average cautious estimate, in days",
    ),
    # A map without a map service: longitude and latitude on plain axes, so it also works offline.
    Measure("Longitude", "AVERAGE ( dim_base[longitude] )", ONE, "For placing a base on the map"),
    Measure("Latitude", "AVERAGE ( dim_base[latitude] )", ONE, "For placing a base on the map"),
    # One engine
    Measure("P10", "AVERAGE ( bi_engine_health[rul_p10] )", WHOLE, "Cautious estimate, in flights"),
    Measure("P50", "AVERAGE ( bi_engine_health[rul_p50] )", WHOLE, "Middle estimate, in flights"),
    Measure("P90", "AVERAGE ( bi_engine_health[rul_p90] )", WHOLE, "Hopeful estimate, in flights"),
    Measure(
        "Width of the range",
        "AVERAGE ( bi_engine_health[range_width] )",
        WHOLE,
        "P90 minus P10, as measured",
    ),
    Measure(
        "Distance from healthy",
        "AVERAGE ( bi_sensor_trend[distance] )",
        ONE,
        "How far a sensor is from a healthy engine, in normal variations",
    ),
    Measure(
        "Top reason",
        _tonight("SELECTEDVALUE ( bi_engine_health[reason_1] )"),
        "",
        "The sensor that moved the last prediction most",
    ),
    Measure(
        "Second reason",
        _tonight("SELECTEDVALUE ( bi_engine_health[reason_2] )"),
        "",
        "The sensor that moved the last prediction second most",
    ),
    # The plan of the last evening
    Measure(
        "Swaps in the plan",
        _tonight("COUNTROWS ( fact_maintenance_plan )") + " + 0",
        WHOLE,
        "Swaps planned for the next 30 days, on the last evening",
    ),
    Measure(
        "Swaps in 7 days",
        _tonight("SUM ( kpi_plan_daily[swaps_7_days] )") + " + 0",
        WHOLE,
        "Swaps planned for the coming week",
    ),
    Measure(
        "Cost of the plan",
        _tonight("SUM ( kpi_plan_daily[expected_cost] )") + " + 0",
        WHOLE,
        "Expected cost of the planned swaps, in made-up units",
    ),
    Measure(
        "Days until start",
        _LAST_DAY
        + "VAR Evening = CALCULATE ( MAX ( dim_date[date] ), dim_date[date_key] = LastDay )\n"
        "VAR FirstDay =\n"
        "    CALCULATE ( MIN ( fact_maintenance_plan[start_date] ), REMOVEFILTERS ( dim_date ),"
        " dim_date[date_key] = LastDay )\n"
        "RETURN\n"
        "    IF ( NOT ISBLANK ( FirstDay ), DATEDIFF ( Evening, FirstDay, DAY ) )",
        WHOLE,
        "Days from the evening of the plan to the start of the swap",
    ),
    Measure(
        "Days of work",
        _LAST_DAY + "VAR FirstDay =\n"
        "    CALCULATE ( MIN ( fact_maintenance_plan[start_date] ), REMOVEFILTERS ( dim_date ),"
        " dim_date[date_key] = LastDay )\n"
        "VAR Done =\n"
        "    CALCULATE ( MIN ( fact_maintenance_plan[end_date] ), REMOVEFILTERS ( dim_date ),"
        " dim_date[date_key] = LastDay )\n"
        "RETURN\n"
        "    IF ( NOT ISBLANK ( FirstDay ), DATEDIFF ( FirstDay, Done, DAY ) )",
        WHOLE,
        "How long the swap takes",
    ),
    Measure(
        "Crews at work",
        _tonight("SUM ( fact_plan_capacity[busy] )"),
        WHOLE,
        "Crews taken by work in progress and waiting repairs",
    ),
    Measure(
        "Crews planned",
        _tonight("SUM ( fact_plan_capacity[planned] )"),
        WHOLE,
        "Crews taken by planned swaps",
    ),
    Measure(
        "Crews in total",
        _tonight("SUM ( fact_plan_capacity[room] )"),
        WHOLE,
        "Jobs that can be done at once",
    ),
    Measure(
        "Spares left",
        _tonight("SUM ( fact_plan_capacity[spares_left] )"),
        WHOLE,
        "Spare engines on the shelf",
    ),
    Measure(
        "Fewest spares left",
        _tonight(
            "MINX ( VALUES ( fact_plan_capacity[day] ),"
            " CALCULATE ( SUM ( fact_plan_capacity[spares_left] ) ) )"
        ),
        WHOLE,
        "Fewest spare engines on the shelf on any day of the plan. At 0 the plan has no slack",
    ),
    Measure(
        "Fallback plans",
        "CALCULATE ( COUNTROWS ( kpi_plan_daily ), kpi_plan_daily[is_fallback] = TRUE () ) + 0",
        WHOLE,
        "Plans made by a fallback rule instead of the optimizer",
    ),
    Measure(
        "Days without a valid plan",
        'CALCULATE ( COUNTROWS ( kpi_plan_daily ), kpi_plan_daily[status] = "infeasible" ) + 0',
        WHOLE,
        "Plans that were impossible, so an alert was given instead",
    ),
    # The comparison: averages over 20 simulated fleets
    _policy("Failures per fleet", "failures", ONE, "Engine failures in 90 days"),
    _policy("Cost per fleet", "cost", WHOLE, "Cost of 90 days, in made-up units"),
    _policy("Wasted flights per fleet", "wasted_life", WHOLE, "Flights left in swapped engines"),
    _policy("Days on the ground per fleet", "downtime", WHOLE, "Aircraft-days not available"),
    _policy("Availability per fleet", "availability", PERCENT, "Share of aircraft-days available"),
    Measure(
        "Cost vs fixed interval",
        "VAR Ours = [Cost per fleet]\n"
        "VAR Theirs =\n"
        '    CALCULATE ( [Cost per fleet], fact_policy_result[policy] = "Fixed interval" )\n'
        "RETURN\n    DIVIDE ( Ours - Theirs, Theirs )",
        "+0%;-0%;0%",
        "Cheaper or dearer than swapping at a fixed interval",
    ),
    Measure(
        "Spread of cost",
        "STDEV.S ( fact_policy_result[cost] )",
        WHOLE,
        "How much the cost varies between simulated fleets",
    ),
    Measure(
        "Cost so far",
        "CALCULATE (\n    SUM ( fact_policy_day[cost] ),\n"
        "    FILTER ( ALL ( dim_date ), dim_date[date_key] <= MAX ( dim_date[date_key] ) )\n)",
        WHOLE,
        "Cost since day 1, for the fleet in the replay",
    ),
    Measure(
        "Failures so far",
        "CALCULATE (\n    SUM ( fact_policy_day[failures] ),\n"
        "    FILTER ( ALL ( dim_date ), dim_date[date_key] <= MAX ( dim_date[date_key] ) )\n)",
        WHOLE,
        "Failures since day 1, for the fleet in the replay",
    ),
    # Data health
    Measure("Checks run", "COUNTROWS ( bi_quality )", WHOLE, "Quality checks in the period"),
    Measure(
        "Checks with a finding",
        "CALCULATE ( COUNTROWS ( bi_quality ), bi_quality[passed] = FALSE () ) + 0",
        WHOLE,
        "Checks that found something, after corrections",
    ),
    Measure(
        "Times the gate closed",
        "CALCULATE ( COUNTROWS ( bi_pipeline_day ), bi_pipeline_day[gate_closed] = TRUE () ) + 0",
        WHOLE,
        "Days on which bad data stopped the pipeline",
    ),
    Measure(
        "Problems caught",
        "DIVIDE (\n"
        "    CALCULATE ( SUM ( bi_fault_score[good] ),"
        ' bi_fault_score[kind] = "Problem caught" ),\n'
        "    CALCULATE ( SUM ( bi_fault_score[total] ),"
        ' bi_fault_score[kind] = "Problem caught" )\n)',
        PERCENT,
        "Injected problems that the checks caught, in the quality test",
    ),
    Measure("Handled right", "SUM ( bi_fault_score[good] )", WHOLE, "Caught or handled right"),
    Measure("Injected", "SUM ( bi_fault_score[total] )", WHOLE, "Injected in the quality test"),
    Measure(
        "Last refreshed",
        "MAX ( bi_pipeline_day[processed_at] )",
        "yyyy-mm-dd hh:mm",
        "When the pipeline last finished a day, in UTC",
    ),
]
HEADLINE = ("Availability", "Failures", "Planned swaps", "Flights", "Late readings")
