# 15. Use NASA's official test engines once

Date: 2026-12-14. Status: accepted.

## Context
If you test a model, change it, and test it again on the same engines, the score creeps up even when the model doesn't get better. It is easy to do without noticing.

## Decision
All choices are made on train and validation engines. The 707 official test engines are used by one script, `ml/official_test.py`, after the last choice. It stores a fingerprint of the model and its data. With any other model it refuses to run.

The report lists every group in which a simple baseline did better.

## Consequences
- The published numbers are from the first and only use.
- The weekly retrained versions are not tested on these engines. They are compared on simulated fleets of validation engines.
- If the model is ever rebuilt in a different way, there is no untouched official test left for it. That has to be said next to its results.
- The script is a reminder, not a lock: anyone can delete the results file. The commit history shows if that happens.
