"""Tests for the parts of the platform check that don't need Databricks."""

import json

from pipelines.platform_check.report import write_report
from pipelines.workspace import scrub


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


def test_power_bi_counts_only_once_it_was_confirmed(tmp_path):
    ran = {"ran_at": "2026-01-01 00:00 UTC", "seconds": 1, "code": "abc1234"}
    confirmed = {"status": "passed", "power_bi_confirmed_on": "2026-12-16", "evidence": {}, **ran}
    for check, row, note in (
        ({"status": "partial", "evidence": {}, **ran}, "Partly confirmed", "not confirmed yet"),
        (confirmed, "Passed", "confirmed by hand,** on Windows on 2026-12-16"),
    ):
        path = tmp_path / "report.md"
        write_report({"checks": {"7": check}}, path)
        text = path.read_text()
        assert f"and Power BI reads gold | {row} |" in text
        assert note in text


def test_power_bi_is_only_recorded_when_its_numbers_were_compared(tmp_path, monkeypatch):
    from pipelines.platform_check import run

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "bi-reconciliation.md").write_text("| Number | SQL | Files | Simulator | Equal |\n")
    reading = docs / "bi-powerbi-reading.json"
    reading.write_text('{"read_on": "2026-12-16", "connection": "warehouse"}')
    results = docs / "platform-check-results.json"
    check = {"status": "partial", "evidence": {}, "ran_at": "x", "seconds": 1, "code": "abc"}
    results.write_text(json.dumps({"checks": {"7": check}}))
    monkeypatch.setattr(run, "REPO", tmp_path)
    monkeypatch.setattr(run, "RESULTS", results)
    monkeypatch.setattr(run, "POWER_BI_READING", reading)
    assert run.record_power_bi() == 1
    (docs / "bi-reconciliation.md").write_text(
        "| Number | SQL | Power BI | Equal |\n| x | 1 | 2 | **no** |\n"
    )
    assert run.record_power_bi() == 1
    assert '"partial"' in results.read_text()
    (docs / "bi-reconciliation.md").write_text(
        "| Number | SQL | Power BI | Equal |\n| x | 1 | 1 | yes |\n"
    )
    assert run.record_power_bi() == 0
    assert '"passed"' in results.read_text()
    assert "confirmed by hand" in (docs / "platform-check.md").read_text()
