# Contract: maintenance plans and the backtest

Simulated aircraft, assumed costs. Costs are in made-up units, see `config/costs.yaml`.

## gold.fact_maintenance_plan

The swaps that were planned on the evening of one simulated day.

Owner: optimizer. Written by `optimizer/jobs/plan.py`. **Freshness:** after each day's predictions.

- **Grain:** one row per aircraft in one day's plan. **Key:** `date_key`, `scenario_key`, `aircraft_id`.
- **Written once** per day and scenario, like the snapshot and the predictions it is based on.

| Column | Type | Meaning |
| --- | --- | --- |
| date_key | int | The evening on which the plan was made |
| scenario_key | string | Crews and shop days, for example `c3-s10` |
| aircraft_id, engine_key, base_key | string | Which aircraft, with which engine, where |
| start_date, end_date | date | Planned swap. `end_date` is the first day it can fly again |
| rul_p10, rul_p50 | double | The prediction behind the decision |
| chance_of_failure | double | Expected chance that the engine fails before the planned start |
| cost | double | Expected cost of this swap |

## gold.fact_plan_status

One row per base and day, also when there was nothing to plan or no valid plan.

- **Key:** `date_key`, `scenario_key`, `base_key`.

| Column | Type | Meaning |
| --- | --- | --- |
| status | string | `optimal`, `feasible` (good, but not proved to be the best), `kept_yesterday`, `most_urgent_first` or `infeasible` |
| gap | double | How far the plan could be from the best one, in percent. Empty for fallbacks |
| seconds | double | Time spent solving |
| swaps | int | Number of planned swaps |
| shortfall | string | For `infeasible`: which limit can't be met, when, and by how much |

`kept_yesterday` and `most_urgent_first` are fallbacks. **Every plan, also a fallback, has passed an independent check against all limits.** An `infeasible` row never comes with a plan.

## gold.fact_plan_capacity

What the planner had to work with on each of the 30 days, and what its plan uses.

- **Key:** `date_key`, `scenario_key`, `base_key`, `day`. Written together with the plan.

| Column | Type | Meaning |
| --- | --- | --- |
| day | date | The coming day |
| room | int | Jobs the base can do at once: the smaller of crews and hangar slots |
| busy | int | Taken by work in progress, and by failed aircraft that wait for a repair |
| planned | int | Planned swaps on this day. `busy + planned` is never more than `room` |
| spares_left | int | Spare engines on the shelf after the plan. Never below zero |

## gold.dim_scenario

| Column | Type | Meaning |
| --- | --- | --- |
| scenario_key | string | `c3-s10` |
| crews_per_base | int | 1 to 5 |
| shop_days | int | 5, 10 or 20 |
| is_default | boolean | True for the settings in `config/simulation.yaml` |

## gold.fact_policy_result

What each policy achieved in each scenario, for the comparison page and its slicers. Simulated
outcomes of 90 days, made by `optimizer/scenarios.py` on this project's computer, because it needs the
truth. **Freshness:** when the settings or the model change, not daily.

- **Grain:** one row per scenario, policy and simulated fleet. **Key:** `scenario_key`, `policy`, `seed`.

| Column | Type | Meaning |
| --- | --- | --- |
| scenario_key | string | `c3-s10` |
| policy | string | `Fixed interval`, `Threshold rule` or `Optimizer` |
| seed | int | The simulated fleet. Equal seeds mean equal engines, flights and failure points |
| failures, downtime, wasted_life, swaps, availability, cost | double | See below |
| settings | string | The tuned settings of the policy in this scenario |

## gold.fact_policy_day

The same comparison day by day, for one fleet: the one that the replay shows.

- **Grain:** one row per scenario, policy, day and base. **Key:** `scenario_key`, `policy`,
  `date_key`, `base_key`.

| Column | Type | Meaning |
| --- | --- | --- |
| date_key | int | Simulated day |
| base_key | string | Airport code |
| aircraft, available | int | Aircraft at this base in the morning, and how many can fly |
| failures, swaps | int | Failures and planned swaps started on this day |
| jobs, spares | int | Crews at work, and spare engines on the shelf |
| cost | double | Cost of this day: swaps, failures, aircraft on the ground and wasted flights |

## docs/backtest-results.json

One entry per seed, policy and model variant, with the metrics below. `docs/backtest-report.md` is made from it.

| Metric | Meaning |
| --- | --- |
| failures | Engines that failed before they were swapped |
| downtime | Aircraft-days on the ground, from swaps, repairs and waiting |
| wasted_life | Flights that were still left in the engines that were swapped early |
| swaps | Planned swaps started |
| availability | Share of aircraft-days on which the aircraft could fly |
| cost | Under the assumptions in `config/costs.yaml` |
| fallback_days | Base-days on which a fallback plan was used |
| life_at_end | Flights still left in the fleet's engines after the last day |
