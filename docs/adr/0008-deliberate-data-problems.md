# 8. Damage the data on purpose, and keep a log

Date: 2026-12-14. Status: accepted.

## Context
Anyone can say their pipeline catches bad data. To prove it, you have to know exactly which data was bad. C-MAPSS is clean, so there is nothing to catch.

## Decision
The simulator adds seven kinds of corruption and two kinds of awkward but correct data to the landing files, and writes every affected reading to a fault log. The log is stored with the truth data, where the pipeline can't read it. The checks built in the next phase are scored against it.

- **No reading gets two problems,** so a missed one can't hide behind another.
- **The files give nothing away.** A file ending like `_b` only means that a second file arrived that hour.
- **Stuck sensors are only used where they can be recognised.** Some healthy C-MAPSS sensors repeat one value for hundreds of flights. `config/sensor_runs.csv`, learned from train engines, says which ones.
- **Problems that stop the pipeline come with a corrected file,** which is delivered only when asked for.
- **Files land every hour.** The spec's five minutes was a placeholder. It would give about 26,000 nearly empty files for this fleet. The interval is one setting.

## Consequences
- Detection rates and false alarms can be measured instead of claimed. A run with `--clean` has no problems at all and shows the false alarms.
- A standard run has only one unit problem and one volume problem, too few to give a rate. Scoring those needs runs with many seeds.
- The problems are invented for this project. Real data can break in other ways.

## Alternatives
- **Damage random cells:** quick, but unlike anything that happens in practice.
- **Use clean data only:** the quality checks could never be tested.
