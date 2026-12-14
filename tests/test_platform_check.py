"""Tests for the parts of the platform check that don't need Databricks."""

from pipelines.platform_check.helpers import scrub
from pipelines.platform_check.report import write_report


def test_scrub_removes_everything_that_identifies_the_account():
    message = (
        "User jane.doe+x@example.com was refused at https://dbc-12-ab.cloud.databricks.com/jobs. "
        "Config: host=https://dbc-12-ab.cloud.databricks.com, account_id=1234\nclient_id=5678"
    )
    cleaned = scrub(message)
    assert cleaned == "User <user> was refused at <workspace>/jobs."


def test_report_never_shows_a_failed_or_missing_check_as_passed(tmp_path):
    ran = {"ran_at": "2026-01-01 00:00 UTC", "seconds": 1, "code": "abc1234"}
    saved = {
        "checks": {
            "2": {"status": "passed", "evidence": {"files": 3}, **ran},
            "3": {"status": "failed", "error": "lost a row", **ran},
            "7": {"status": "partial", "evidence": {}, **ran},
        }
    }
    path = tmp_path / "report.md"
    write_report(saved, path)
    results = {
        line.split("|")[1].strip(): line.split("|")[3].strip()
        for line in path.read_text().splitlines()
        if line.startswith("| ") and "---" not in line
    }
    assert results["2"] == "Passed"
    assert results["3"] == "**Failed**"
    assert results["7"] == "Partly confirmed"
    assert results["1"] == "Not run"
    assert "lost a row" in path.read_text()
