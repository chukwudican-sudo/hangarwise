# 14. Calibrate the range on noisy simulated fleets

Date: 2026-12-14. Status: accepted.

## Context
The planner uses P10, the cautious estimate: one in ten engines should last shorter. The model learns from NASA's records, but the fleet's sensors are noisier, on purpose. A weekly drift check showed that 13 of 70 features looked different in the fleet, nearly all of them measures of spread.

## Decision
Keep learning from NASA's records. Correct the range on two simulated fleets made from **validation** engines, with the same noise as the real fleet. Correct P10 and P90 separately, and separately for each group of similar predictions.

This was chosen by a test on validation engines, cut in two halves so that no engine calibrated its own range. The share of engines that lasted shorter than P10, over seven groups of predictions, went from between 5% and 16% to between 8% and 13%. The goal is 10% everywhere. The full comparison is in `docs/calibration-study.md`, made by `python -m ml.calibration_study`.

Adding noisy copies to the **training** data was tried as well. It made the typical error slightly larger and hardly changed P10, so it was left out.

## Consequences
- P10 can be taken at its word, also close to failure. On NASA's official test engines, 11% lasted shorter.
- On clean data the range is a little wider than it needs to be.
- If the fleet's noise changes, the calibration has to be made again. The weekly drift report would show that.

## Alternatives
- **One correction for all predictions:** simpler, but a shift that is right at 150 flights is far too large at 10.
- **Calibrate on the fleet itself:** that would be learning from the backtest engines.
