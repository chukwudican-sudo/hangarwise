# 16. One plan per base, checked by separate code

Date: 2026-12-14. Status: accepted.

## Context
Every evening, someone has to decide which engines to swap on which of the next 30 days. Crews, hangar slots and spare engines are limited, and 70% of a base's aircraft must stay available. A plan that breaks one of those limits is worse than no plan, because people would act on it.

## Decision
Solve one small problem per base with OR-Tools CP-SAT. Each aircraft and start day has one yes/no variable. A swap counts against the limits on every day it runs, not only on the day it starts.

What it minimises is an expected cost per choice:

- **Swap on day D:** the chance that the engine fails first, times the cost of a failure, plus the planned swap and the flights thrown away.
- **Don't plan a swap:** the chance of a failure over the whole 30 days and the ten days after, plus a planned swap later. Without those ten days, a plan that is made again every evening could push a swap away forever.

The chance of failure comes from the model's P10, P50 and P90, with straight lines between them. Before P10 the shape was measured on validation engines (`python -m optimizer.early_failures`): hardly any engine fails in the first half of that time. A straight line there made the planner swap healthy engines weeks too early.

Every plan then goes through `optimizer/check.py`. It shares no code with the planner and counts each limit day by day. If there is no good plan, the order is:

1. yesterday's plan, if it still passes the check
2. the most urgent engines first, if that passes the check
3. no plan, and an alert that says which limit can't be met and by how much

## Consequences
- On 25 small cases, the plan costs the same as the best one found by trying every possible plan.
- The solver's effort is limited by the work it does, not by the clock. A busy computer finds the same plan as an idle one.
- An aircraft that has just received an engine can't be planned until its first flight, because there is nothing to predict from yet.

## Alternatives
- **One plan for the whole fleet:** gives the same answer, because bases share nothing, and is much slower to solve.
- **Only use P10 as a deadline:** that is the threshold rule, which the optimizer is compared with.
- **Trust the solver:** a mistake in the model would then be published as a valid plan.
