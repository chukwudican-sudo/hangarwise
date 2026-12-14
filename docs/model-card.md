# Model card: remaining useful life

**What it does:** predicts how many flights a simulated jet engine has left, as a best estimate and a range (P10, P50, P90).

**What it must not be used for:** real aircraft or real engines. It has only ever seen simulated data.

## Data

NASA C-MAPSS, a public simulation of turbofan engines running until they fail.

| Engines | Used for |
| --- | --- |
| 425 train engines | Fitting the model |
| 142 validation engines | Calibrating the range, as noisy simulated fleets. Deciding whether a new version is better |
| 142 backtest engines | Not used for the model at all. The maintenance comparison runs on these |
| 707 official test engines | One final test. See `official-test-report.md` |

## How it works

- 70 features from 14 sensors: how far each sensor is from a healthy engine in the same flying condition, and how it moved over the last 5 and 20 flights. Plus the number of flights done and the engine model.
- Two XGBoost models: one for the best estimate, one for P10, P50 and P90.
- The range is corrected per group of similar predictions, so that P10 means what it says close to failure too.
- Settings were chosen by cross-validation on train engines. See `model-selection.md`.

## Results

On the 707 official test engines, against the true remaining life without a cap:

| | Model | Straight line on the sensors | No sensors |
| --- | --- | --- | --- |
| Typical error (RMSE), all engines | 28.7 flights | 37.7 | 52.7 |
| Typical error, last 25 flights | 6.9 flights | 26.3 | 51.4 |
| Engines that lasted shorter than P10 (should be 10%) | 11% | 16% | 15% |
| Engines inside P10 to P90 (should be 80%) | 80% | 81% | 83% |
| Average width of the range | 70 flights | 107 | 141 |

## Where it is weak

- **Far from failure.** With more than 150 flights left, the straight line has a smaller error: 40.6 against 46.4 flights. Early in life there is hardly any wear to see, and the model tends to predict too little life for engines that turn out to live very long.
- **SIM-400 engines**, which fly in six conditions and can fail in two ways, have the largest errors, and only 74% of them fall inside the range.
- **On the simulated fleet the errors are larger than on NASA's clean records,** because the fleet's sensors are noisier. On fleets of validation engines, the error in the last 25 flights was 7.8 flights instead of 6.5. See `calibration-study.md`.
- A stuck sensor is only noticed after 15 equal values. Until then its values count.
- A new engine without any flights is predicted from its model and age alone, with a very wide range.

## How it stays up to date

- Every seventh simulated day it is retrained with the engines that have really failed in the fleet by then. Engines that were swapped early are left out, because nobody knows when they would have failed.
- A new version only becomes champion if its P10 loss is lower, it isn't worse close to failure, and its P10 is still honest.
- Every week the fleet's features are compared with the training data. Some features always show as changed: the fleet's extra sensor noise makes the "spread" features larger than in NASA's records. That is known, and the calibration takes care of it.

## Every prediction comes with reasons

The three sensors that moved a prediction most are stored next to it, from XGBoost's own contributions, which add up exactly to the prediction. They show what the model looked at. They don't prove what is wrong with the engine.
