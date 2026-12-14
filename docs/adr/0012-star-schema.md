# 12. A star schema with readable keys

Date: 2026-12-14. Status: accepted.

## Context
Power BI works best with a star: facts in the middle, dimensions around them, and simple one-way relationships. Aircraft change engines and bases over time, so a plain list of aircraft would show old flights at the wrong base.

## Decision
- `dim_engine` is a Type 2 dimension: one row per engine life and base. Every fact points to the row that was valid when it happened.
- Keys are readable text, such as `AC-00012-L02@202601150500`, made from the engine life and the start of the period. They are the same on every run, so a rebuild never breaks a relationship.
- `fact_aircraft_day` holds one row per aircraft per day. It isn't in the original design, but availability is a headline number, and counting it from raw events inside Power BI would be slow and easy to get wrong.
- Headline numbers are SQL views in `sql/`. Power BI has to show the same values.

## Consequences
- An analyst can read the keys while checking a number.
- Text keys take more space than numbers. At this size that doesn't matter. At a much larger size it would.
- The tables for predictions, plans and scenarios have a contract now and are filled in later phases.

## Alternatives
- **Counters as keys (1, 2, 3):** smaller, but a rebuild could number the rows differently.
- **One wide table:** simple to start with, but it repeats every aircraft detail on every flight, and mixes facts of different detail.
