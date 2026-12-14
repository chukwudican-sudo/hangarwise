# 10. Stop the pipeline when the data can't be trusted

Date: 2026-12-14. Status: accepted.

## Context
A wrong maintenance plan is worse than a late one. If one base suddenly reports kelvin instead of rankine, the model would see cold, healthy engines. But stopping for every small problem would make the pipeline useless.

## Decision
Give every check a severity:

- **warn:** write it down and continue. Example: one sensor is stuck. Its values are flagged, and the features leave them out.
- **quarantine:** set the bad rows aside and continue. Example: a file was delivered twice.
- **stop:** end the run with an error, so nothing after silver is updated. Examples: wrong units, most of a base's data missing, or readings from an aircraft nobody knows.

Every run checks its own day, and checks every day that is still open again. So once a corrected file has landed, the gate opens by itself.

## Consequences
- One bad day at one base stops the whole fleet's pipeline. That is strict, but simple and safe.
- "Nothing was checked" is never treated as "nothing is wrong". A reading without a known aircraft stops the pipeline, because the checks per base would silently skip it.
- A check on an old day only uses what had arrived by then, plus corrections. Running it again gives the same answer.
- Limits are learned from train engines or set on validation fleets, never on the backtest fleet. `docs/data-quality-report.md` shows how well they work.

## Alternatives
- **Only stop the affected base:** less disruptive, but the fleet-wide plan would mix fresh and old data.
- **Only warn:** then nobody has to act, and bad data reaches the model.
