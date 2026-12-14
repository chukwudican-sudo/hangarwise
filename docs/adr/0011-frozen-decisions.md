# 11. Freeze what was known on each day

Date: 2026-12-14. Status: accepted.

## Context
Data keeps improving after the fact. A flight from January 4 may only arrive on January 6, and a wrong file may be corrected a day later. If a plan made on January 5 is judged with tables that already include all that, it looks smarter or dumber than it was.

## Decision
Every evening, write one `decision_snapshot` row for every installed engine: its features, worked out only from readings that had arrived by then. A snapshot is written once. Later runs, late data and backfills never change it.

Current tables do change. A late flight rebuilds the features of its whole engine life, so today's features are always the best available.

## Consequences
- The backtest can ask "was that a good decision, given what was known?"
- Sensor flags are worked out again for each snapshot. The flag table may already know that a sensor was stuck, when nobody could have known it that evening.
- While the quality gate is closed, no decision is made and nothing is frozen. Once a corrected file has landed and the gate is open again, that day is processed and frozen with the corrected data.
- A reading that was corrected later is left out of older snapshots. Its old value was wrong, and its new value wasn't known yet.
- The snapshot table repeats feature values that also exist in `engine_features`. That is the price of not having to trust a reconstruction.

## Alternatives
- **Delta time travel:** can show old table versions, but they expire, and a backfill creates versions in the wrong order.
- **Filter by arrival time when needed:** works for readings, but not for flags, corrections and predictions.
