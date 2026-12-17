"""The dashboards must show the same numbers as the reports."""

import json
import re

from bi.publish import fault_score
from pipelines.gold import SQL
from simulator.source import REPO


def test_quality_score_equals_the_published_report():
    report = (REPO / "docs" / "data-quality-report.md").read_text()
    rows = {
        name: (first, second)
        for name, first, second in re.findall(
            r"\| (\w+) \| ([\d,]+) \| ([\d,]+) \| [\d.]+% \|", report
        )
    }
    table = fault_score()
    assert len(table) == len(rows) == 11
    for row in table.itertuples():
        shown = rows[row.what.lower().replace(" ", "_")]
        assert (f"{row.good:,}", f"{row.total:,}") == shown


def test_every_dashboard_table_has_a_contract():
    contract = (REPO / "docs" / "contracts" / "dashboards.md").read_text()
    for path in (SQL / "bi").glob("*.sql"):
        assert path.stem in contract, path.stem


def test_power_bi_numbers_are_read_in_the_order_of_the_headline(tmp_path):
    from bi.powerbi.model import HEADLINE
    from bi.reconcile import from_power_bi

    assert from_power_bi(tmp_path / "missing.json") is None
    path = tmp_path / "reading.json"
    values = {name: float(i) for i, name in enumerate(reversed(HEADLINE))}
    path.write_text(json.dumps({"values": values}))
    assert from_power_bi(path) == [values[name] for name in HEADLINE]
