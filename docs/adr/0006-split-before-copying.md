# 6. Split the engines before making any synthetic copy

Date: 2026-12-14. Status: accepted.

## Context
The simulated fleet copies NASA's engines many times, with small changes. If a copy of a training engine ended up in the final test, the model would be tested on something it has already seen, and the result would look better than it is.

## Decision
Split NASA's 709 run-to-failure engines once, at random within each of the four subsets: 60% train, 20% validation, 20% backtest. Store the result in `config/partitions.csv` and never change it. Every synthetic engine stays in the partition of its original. NASA's official test engines are a fourth group, used once at the end.

Sensor statistics that shape the synthetic engines are learned from train engines only.

## Consequences
- 425 engines to train on, 142 to tune with, 142 for the final backtest.
- The split command refuses to write a different split over the existing one.
- Tests check that the fleet only flies engines from its own partition, and that training labels never include a backtest engine.
- With only 20 backtest engines in FD001 and FD003, results for those two engine models will vary more from seed to seed.

## Alternatives
- **Split the synthetic engines instead:** simple, but copies of one original would land on both sides.
- **70/15/15:** more training data, but only about 15 backtest engines for the small subsets.
