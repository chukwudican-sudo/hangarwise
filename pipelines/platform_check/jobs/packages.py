"""Prove that the model and optimizer libraries install and work on Databricks."""

import json

import numpy as np
import ortools
import xgboost
from ortools.sat.python import cp_model

# Optimizer: pick the larger of two numbers that can't both be chosen.
model = cp_model.CpModel()
a, b = model.new_bool_var("a"), model.new_bool_var("b")
model.add(a + b <= 1)
model.maximize(3 * a + 5 * b)
solver = cp_model.CpSolver()
solver.parameters.max_time_in_seconds = 10
solved = solver.solve(model) == cp_model.OPTIMAL and solver.objective_value == 5

# Model: a quantile model, the kind the remaining-life predictions will need.
rng = np.random.default_rng(42)
x = rng.uniform(0, 10, (500, 1))
y = 2 * x[:, 0] + rng.normal(0, 1, 500)
low = xgboost.XGBRegressor(objective="reg:quantileerror", quantile_alpha=0.1, n_estimators=50)
low.fit(x, y)
share_below = float((y < low.predict(x)).mean())

print(
    "RESULT "
    + json.dumps(
        {
            "ortools": ortools.__version__,
            "xgboost": xgboost.__version__,
            "optimizer_solved": bool(solved),
            "share_below_p10": round(share_below, 3),
        }
    )
)
