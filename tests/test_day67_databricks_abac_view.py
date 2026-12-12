"""Day 67 Databricks: the compiled ABAC policies (base-table row filter + two view column masks) give the same report
in DuckDB as plain Python, result.json and policies.sql are current, the policy SQL has the documented shape, and
run_databricks reports the cloud cases (match, mismatch, compute refused, policies refused) correctly."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-67-store-manager-view-abac"
spec = importlib.util.spec_from_file_location("abac_view67", FEATURE / "abac_view.py")
av = importlib.util.module_from_spec(spec)
spec.loader.exec_module(av)


def test_duckdb_matches_python_and_result_json():
    rep = av.local_report()
    assert rep == av.expected()
    s = av.summarise(rep)
    saved = json.loads((FEATURE / "result.json").read_text())
    assert {k: saved[k] for k in s} == json.loads(json.dumps(s))
    assert s["base_table"]["rows"] == 18 and s["view"]["rows"] == 15
    assert s["view"]["policies"] == 3 <= av.MAX_POLICIES and s["base_table"]["policies"] == 1
    assert s["view"]["cards_masked"] and set(s["view"]["cashiers_per_store"].values()) == {2}


def test_layers():
    view_sql = av.effective("store_manager_sales")
    assert "not_training_store(store_id)" in view_sql and "last4(loyalty_card)" in view_sql
    base_sql = av.effective("pos_sales")
    assert "last4" not in base_sql and "short_hash" not in base_sql


def test_policy_sql_shape_and_policies_file():
    rf = av.policy_sql(*av.POLICIES[0])
    assert "ROW FILTER" in rf and rf.endswith("USING COLUMNS (c)") and "TO `account users` FOR TABLES" in rf
    cm = av.policy_sql(*av.POLICIES[1])
    assert "ON TABLE workspace.cmf_day67_abac.store_manager_sales COLUMN MASK" in cm and cm.endswith("ON COLUMN c")
    text = (FEATURE / "policies.sql").read_text()
    assert all(av.policy_sql(*p) in text for p in av.POLICIES)


class FakeApi:
    def __init__(self, reports=None, error_on=None, error="boom"):
        self.reports, self.error_on, self.error, self.sql = reports, error_on, error, []

    def __call__(self, method, path, body=None):
        if path == "/api/2.0/sql/warehouses":
            return {"warehouses": [{"id": "abc", "enable_serverless_compute": True}]}
        text = body["statement"]
        self.sql.append(text)
        if self.error_on and self.error_on in text and not text.startswith("DROP"):
            return {"statement_id": "s", "status": {"state": "FAILED", "error": {"message": self.error}}}
        data = []
        if text.lstrip().startswith("SELECT store_id"):
            src = "store_manager_sales" if "store_manager_sales" in text else "pos_sales"
            data = [[r["store_id"], str(r["sales"]), str(r["usd"]), str(r["cashiers"]), r["first_card"],
                     r["first_cashier"]] for r in self.reports[src]]
        return {"statement_id": "s", "status": {"state": "SUCCEEDED"}, "result": {"data_array": data}}


def test_cloud_match(capsys, monkeypatch):
    monkeypatch.setattr(av.time, "sleep", lambda s: None)
    api = FakeApi(av.expected())
    assert av.run_databricks(api) == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "15 sales" in out and "SET TAG ON COLUMN" in out
    assert any(s.startswith("DROP SCHEMA") for s in api.sql[-4:])


def test_cloud_mismatch_unmasked(capsys, monkeypatch):
    monkeypatch.setattr(av.time, "sleep", lambda s: None)
    rep = av.expected()
    rep["store_manager_sales"][0]["first_card"] = "4000000000"
    assert av.run_databricks(FakeApi(rep)) == 1
    assert "::error" in capsys.readouterr().out


def test_cloud_refused(capsys, monkeypatch):
    monkeypatch.setattr(av.time, "sleep", lambda s: None)
    assert av.run_databricks(FakeApi(error_on="CREATE SCHEMA",
                                     error="The request could not be processed by the warehouse")) == 0
    assert av.run_databricks(FakeApi(error_on="CREATE OR REPLACE POLICY",
                                     error="PERMISSION_DENIED: ABAC on views is not enabled")) == 0
    assert av.run_databricks(FakeApi(error_on="CREATE SCHEMA", error="syntax error")) == 1
    out = capsys.readouterr().out
    assert out.count("::warning") == 2 and out.count("::error") == 1


def test_tag_fallback(capsys, monkeypatch):
    monkeypatch.setattr(av.time, "sleep", lambda s: None)
    api = FakeApi(av.expected(), error_on="SET TAG ON COLUMN", error="PARSE_SYNTAX_ERROR")
    assert av.run_databricks(api) == 0
    assert "ALTER VIEW" in capsys.readouterr().out
