"""Shared test fixtures."""

import pytest


@pytest.fixture(scope="session")
def spark(tmp_path_factory):
    """One Spark session for the whole test run, because starting Spark is slow."""
    # Imported here so that tests without Spark don't need it installed.
    from pipelines.local_spark import local_spark

    session = local_spark(tmp_path_factory.mktemp("spark"), app_name="assetiq-tests")
    yield session
    session.stop()
