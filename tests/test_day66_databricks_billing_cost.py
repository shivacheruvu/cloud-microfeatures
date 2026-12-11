"""Day 66 Databricks: the look-alike cost rows follow the documented model (compounding discounts, add-on rows,
retraction + restatement), DuckDB and plain Python agree on the report, result.json is current, and run_databricks
reports the cloud cases (match, compute refused, table not readable, broken discount math) correctly."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-66-grocery-spend-billing-cost"
spec = importlib.util.spec_from_file_location("billing_cost66", FEATURE / "billing_cost.py")
bc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bc)


def test_discounts_compound():
    assert round(bc._effective(100.0, [("Promotional", 0.2), ("Contractual", 0.1)]), 6) == 72.0
    assert bc._effective(100.0, []) == 100.0


def test_correction_rows_cancel():
    rows = [r for r in bc.cost_rows() if r["related_usage_record_id"] == bc.CORRECTED[0]]
    assert sorted({r["record_type"] for r in rows}) == ["ORIGINAL", "RESTATEMENT", "RETRACTION"]
    usage = sum(r["list_cost"] for r in rows if r["charge_type"] == "USAGE")
    assert round(usage, 4) == round(bc.CORRECTED[1] * 0.35, 4)


def test_duckdb_matches_python_and_result_json():
    rep = bc.local_report()
    assert rep == bc.expected()
    assert rep["compound_mismatches"] == 0 and rep["additive_mismatches"] > 0
    s = bc.summarise(rep)
    assert s["originals_only_overcount_usd"] > 0
    saved = json.loads((FEATURE / "result.json").read_text())
    assert {k: saved[k] for k in s} == json.loads(json.dumps(s))


class FakeApi:
    def __init__(self, results=None, error=None):
        self.results, self.error, self.calls = list(results or []), error, 0

    def __call__(self, method, path, body=None):
        if path == "/api/2.0/sql/warehouses":
            return {"warehouses": [{"id": "abc", "enable_serverless_compute": True}]}
        if self.error:
            return {"statement_id": "s", "status": {"state": "FAILED", "error": {"message": self.error}}}
        data = self.results.pop(0)
        return {"statement_id": "s", "status": {"state": "SUCCEEDED"}, "result": {"data_array": data}}


def test_cloud_match(capsys):
    api = FakeApi([[["2026-11-01", "63.95", "57.55", "3.50", "59.72"]], [["supply_chain", "60.38", "48.83"]],
                   [["18", "0", "7"]]])
    assert bc.run_databricks(api) == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "supply_chain $48.83" in out


def test_cloud_bad_discount_math(capsys):
    assert bc.run_databricks(FakeApi([[], [], [["18", "2", "7"]]])) == 1
    assert "::error" in capsys.readouterr().out


def test_cloud_refused_and_unreadable(capsys):
    assert bc.run_databricks(FakeApi(error="The request could not be processed by the warehouse")) == 0
    assert bc.run_databricks(FakeApi(error="[TABLE_OR_VIEW_NOT_FOUND] system.billing.cost not found")) == 0
    assert bc.run_databricks(FakeApi(error="syntax error at line 1")) == 1
    out = capsys.readouterr().out
    assert out.count("::warning") == 2 and out.count("::error") == 1
