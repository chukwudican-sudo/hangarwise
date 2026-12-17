"""What a healthy engine looks like, for the made-up engines instead of NASA's."""

import pytest

from pipelines.features import FEATURE_SENSORS
from pipelines.gold import Reference, load_reference
from quality.limits import load_limits


@pytest.fixture(scope="session")
def limits(inputs):
    """The real limits, but with healthy values learned from the made-up train engines."""
    real = load_limits()
    models = {"FD001": "SIM-100", "FD002": "SIM-200", "FD003": "SIM-300", "FD004": "SIM-400"}
    hot = {sensor for _, _, sensor, _ in real.healthy_temperatures}
    stats = inputs.stats[inputs.stats["sensor"].isin(hot)]
    runs = inputs.runs[inputs.runs["longest_run"] < real.stuck_after_flights]
    return type(real)(
        **vars(real)
        | {
            "lively_sensors": tuple((models[r.subset], r.sensor) for r in runs.itertuples()),
            "healthy_temperatures": tuple(
                (models[r.subset], int(r.regime), r.sensor, float(r.mean))
                for r in stats.itertuples()
            ),
        }
    )


@pytest.fixture(scope="session")
def reference(inputs):
    """The real bases, but healthy levels learned from the made-up train engines."""
    models = {"FD001": "SIM-100", "FD002": "SIM-200", "FD003": "SIM-300", "FD004": "SIM-400"}
    stats = inputs.stats[inputs.stats["sensor"].isin(FEATURE_SENSORS)]
    levels = tuple(
        (models[r.subset], int(r.regime), r.sensor, float(r.mean), float(r.within_sd))
        for r in stats.itertuples()
    )
    return Reference(bases=load_reference().bases, levels=levels)
