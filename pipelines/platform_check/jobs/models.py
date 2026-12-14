"""Register two versions of a tiny model and swap which one is the champion.

Version 1 multiplies by 2 and version 2 multiplies by 3, so a prediction for 10 shows which
version was really loaded.
"""

import argparse
import json

import mlflow
import pandas as pd
from mlflow import MlflowClient
from pyspark.sql import SparkSession
from sklearn.linear_model import LinearRegression

parser = argparse.ArgumentParser()
parser.add_argument("--model", required=True, help="catalog.schema.model")
args = parser.parse_args()

spark = SparkSession.builder.getOrCreate()
user = spark.sql("SELECT current_user()").first()[0]

mlflow.set_registry_uri("databricks-uc")
mlflow.set_experiment(f"/Users/{user}/assetiq_platform_check")
client = MlflowClient()

inputs = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0]})
versions = []
for factor in (2.0, 3.0):
    model = LinearRegression().fit(inputs, inputs["x"] * factor)
    with mlflow.start_run(run_name=f"times_{factor:.0f}"):
        mlflow.log_param("factor", factor)
        info = mlflow.sklearn.log_model(
            model,
            name="model",
            # Unity Catalog refuses models without a signature. MLflow works it out from this.
            input_example=inputs,
            registered_model_name=args.model,
        )
    versions.append(int(info.registered_model_version))


def champion_prediction() -> float:
    champion = mlflow.sklearn.load_model(f"models:/{args.model}@champion")
    return round(float(champion.predict(pd.DataFrame({"x": [10.0]}))[0]), 6)


client.set_registered_model_alias(args.model, "champion", versions[0])
client.set_registered_model_alias(args.model, "challenger", versions[1])
before = champion_prediction()

# Promote the challenger. This is the same step the weekly training job will do later.
client.set_registered_model_alias(args.model, "champion", versions[1])
client.set_registered_model_alias(args.model, "challenger", versions[0])
after = champion_prediction()

print(
    "RESULT "
    + json.dumps(
        {
            "versions": versions,
            "champion_predicts_before": before,
            "champion_predicts_after": after,
            "mlflow": mlflow.__version__,
        }
    )
)
