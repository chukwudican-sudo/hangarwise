# 17. How the three policies are compared

Date: 2026-12-14. Status: accepted.

## Context
The claim of this project is that planning with predictions beats swapping engines at a fixed interval. It is easy to make that look true by accident: with a badly chosen interval, with a lucky fleet, or by changing things until the result looks good.

## Decision
- **Everyone is at their best.** The interval, the threshold and the optimizer's weights are all tuned on the same ten validation fleets, for the lowest cost (`python -m optimizer.tune`).
- **Same luck.** In each of the 20 backtest fleets, all policies face the same engines, flights and failure points. The difference is taken within each fleet first and averaged afterwards, with a 95% interval. If the interval includes zero, the report says "not clear".
- **Same limits.** Crews, slots, spares and the 70% rule apply to all three.
- **Locked.** The results file remembers the settings, costs and model. Running the backtest again after a change needs a reason, and the reason is printed in the report.
- **Two versions of the model.** Once retrained every week, as in the real pipeline, and once frozen before day 1.
- **The end of the period counts.** A policy could look cheap by leaving worn engines for the next quarter. So the report shows the cost again after crediting the flights that are left on the last day.
- **What-if scenarios.** All three policies are tuned again for every number of crews and every repair time. For the optimizer this was added after the first report, in which it clearly lost when crews or spares were scarce. So the report shows both versions, and says in which order it happened.
- **Wrong assumptions.** Every cost and duration is changed by plus and minus 50%. Both simple rules are tuned again each time, and the optimizer isn't.

Predictions are prepared once per simulated fleet. That works because a prediction depends only on an engine's own past flights, not on the policy. A test compares them with the features the real pipeline would have made.

## Consequences
- The results say what would happen in this simulation, under made-up costs. They aren't savings in the real world.
- The 20 fleets share 142 NASA engines. The intervals cover the luck of the fleets, not how other engines would behave.
- Sensor data are clean in the backtest. Bad data are tested separately (ADR 10).

## Alternatives
- **Compare two averages:** the fleets differ more from each other than the policies do, so real differences would disappear in the noise.
- **One long simulation:** gives one number and no idea how sure it is.
