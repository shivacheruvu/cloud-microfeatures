"""Day 64 Databricks: the local file-pruning model picks `dept` for the analyst workload, the CREATE TABLE formula
gives the same table and answers in DuckDB as in Python, and the cloud runner handles OPTIMIZE EXTENDED's output
(key chosen, skipped, Beta off, compute refused) against a fake Statement Execution API. No credentials."""
import importlib.util
import json
from pathlib import Path

import duckdb
import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-64-sales-layout-optimize-extended"
spec = importlib.util.spec_from_file_location("day64_layout", FEATURE / "layout_pick.py")
lp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lp)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_json_is_current():
    assert {k: v for k, v in RESULT.items() if k != "engine"} == json.loads(json.dumps(lp.summarise()))


def test_local_pick_is_the_department():
    assert RESULT["local_pick"] == ["dept"]
    sc = RESULT["pruning_rate_by_key"]
    assert sc["dept"] == max(sc.values()) and sc["dept"] > 3 * sc["sale_date"]
    assert RESULT["workload_by_column"] == {"dept": 8, "sale_date": 3, "store_id": 1}


def test_pruning_model_by_hand():
    rs = lp.rows()
    dairy = lp.WORKLOAD[0]
    assert lp.files_read(rs, ("dept",), dairy) == 1           # one department per file
    assert lp.files_read(rs, ("sale_date",), dairy) == 8      # every file has every department


def test_duckdb_table_matches_python_rows_and_answers():
    c = duckdb.connect()
    c.execute(lp.create_sql("duckdb"))
    got = c.execute("SELECT store_id, CAST(sale_date AS VARCHAR), dept, units, CAST(sales AS DOUBLE) FROM pos_sales "
                    "ORDER BY 1, 2, 3").fetchall()
    want = sorted((r["store_id"], r["sale_date"], r["dept"], r["units"], r["sales"]) for r in lp.rows())
    assert got == want and len(got) == lp.N
    for q in lp.WORKLOAD:
        n, s = c.execute(lp.query_sql(q, "pos_sales")).fetchone()
        assert [n, round(s, 2)] == RESULT["answers"][q[0]], q[0]


def test_databricks_sql_shape():
    sql = lp.create_sql()
    assert sql.startswith(f"CREATE OR REPLACE TABLE {lp.TABLE} AS") and "range(720)" in sql and "element_at(" in sql
    assert "/* cmf day64 q01_dept_dairy abc */" in lp.query_sql(lp.WORKLOAD[0], tag="abc")


COLS = ["operation_type", "operation_id", "status", "detail"]


class FakeApi:
    """Statement Execution API: answers workload queries from DuckDB, returns a canned OPTIMIZE EXTENDED result."""

    def __init__(self, extended=None, fail_on=None, fail_msg=""):
        self.db = duckdb.connect()
        self.db.execute(lp.create_sql("duckdb"))
        self.extended, self.fail_on, self.fail_msg, self.statements = extended, fail_on, fail_msg, []

    def __call__(self, method, path, body=None):
        if path == "/api/2.0/sql/warehouses":
            return {"warehouses": [{"id": "w1", "enable_serverless_compute": True}]}
        text = body["statement"]
        self.statements.append(text)
        if self.fail_on and self.fail_on in text:
            return {"status": {"state": "FAILED", "error": {"message": self.fail_msg}}}
        if text.startswith("SELECT /* cmf day64"):
            n, s = self.db.execute(text.replace(lp.TABLE, "pos_sales")).fetchone()
            return {"status": {"state": "SUCCEEDED"}, "manifest": {"schema": {"columns": [{"name": "n"}, {"name": "sales"}]}},
                    "result": {"data_array": [[str(n), str(s)]]}}
        if text.endswith(" EXTENDED"):
            return {"status": {"state": "SUCCEEDED"}, "manifest": {"schema": {"columns": [{"name": c} for c in COLS]}},
                    "result": {"data_array": self.extended}}
        return {"status": {"state": "SUCCEEDED"}}


def chosen(cols):
    return [["AUTO_CLUSTERING_COLUMN_SELECTION", "op1", "SUCCESS",
             json.dumps({"recommended_clustering_columns": cols, "calculated_pruning_improvement": 0.5})],
            ["COMPACTION", "op2", "SUCCESS", "{}"]]


def test_key_chosen_matches_local(capsys):
    api = FakeApi(chosen(["dept"]))
    assert lp.run_databricks(api) == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "chose (dept): matches the local pick" in out
    assert api.statements[-1].startswith("DROP SCHEMA IF EXISTS workspace.cmf_day64_layout CASCADE")
    assert any(s.endswith("CLUSTER BY AUTO") for s in api.statements)
    assert sum(s.startswith("SELECT /* cmf day64") for s in api.statements) == 12


def test_key_chosen_differs_is_still_a_notice(capsys):
    assert lp.run_databricks(FakeApi(chosen(["sale_date", "dept"]))) == 0
    assert "differs from the local pick" in capsys.readouterr().out


def test_small_table_skipped_reports_the_reason(capsys):
    rows = [["AUTO_CLUSTERING_COLUMN_SELECTION", "op1", "SKIPPED", "Table is too small for automatic key selection"]]
    assert lp.run_databricks(FakeApi(rows)) == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "SKIPPED: Table is too small" in out


def test_missing_output_columns_fail():
    assert lp.verdict(lp.parse_extended([], ["path", "metrics"]), ["dept"])[0] == "error"


@pytest.mark.parametrize("fail_on,msg,level", [
    ("CREATE SCHEMA", "The request could not be processed by the warehouse.", "::warning"),
    (" EXTENDED", "[PARSE_SYNTAX_ERROR] Syntax error at or near 'EXTENDED'", "::warning"),
    ("ENABLE PREDICTIVE OPTIMIZATION", "Predictive optimization is not enabled for this workspace", "::warning"),
    (" EXTENDED", "INTERNAL_ERROR boom", "::error"),
])
def test_refusals(capsys, fail_on, msg, level):
    api = FakeApi(chosen(["dept"]), fail_on=fail_on, fail_msg=msg)
    assert lp.run_databricks(api) == (1 if level == "::error" else 0)
    assert level in capsys.readouterr().out
    if fail_on != "CREATE SCHEMA":
        assert api.statements[-1].startswith("DROP SCHEMA")


def test_wrong_workload_answer_fails(capsys):
    api = FakeApi(chosen(["dept"]))
    api.db.execute("UPDATE pos_sales SET units = units + 1, sales = sales + 1 WHERE dept = 'meat'")
    assert lp.run_databricks(api) == 1
    assert "workload answers differ" in capsys.readouterr().out
