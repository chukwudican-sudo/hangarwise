"""Shared test fixtures."""

import pytest

from pipelines.local_spark import local_spark


@pytest.fixture(scope="session")
def spark(tmp_path_factory):
    """One Spark session for the whole test run, because starting Spark is slow."""
    session = local_spark(tmp_path_factory.mktemp("spark"), app_name="assetiq-tests")
    yield session
    session.stop()
