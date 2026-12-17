"""Day 72 Databricks: the contribution analysis behind ai_top_drivers. DuckDB and plain Python agree, the injected
causes (CHI02 dairy cooler, pickup produce promo) come out as drivers, result.json and drivers.sql are current, and
run_databricks reports the cloud cases (match, mismatch, compute refused, function refused) correctly."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-72-dairy-drop-drivers"
spec = importlib.util.spec_from_file_location("drivers72", FEATURE / "drivers.py")
dr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dr)


def test_engines_agree_and_result_current():
    py = dr.python_drivers()
    assert py == dr.duckdb_drivers()
    saved = json.loads((FEATURE / "result.json").read_text())
    s = dr.summarise(py)
    assert {k: saved[k] for k in s} == json.loads(json.dumps(s))
    assert (FEATURE / "drivers.sql").read_text().endswith(dr.driver_sql() + ";\n")


def test_injected_causes_are_found():
    drv = {tuple(r["contributor"]): r for r in dr.python_drivers()}
    cooler = drv[("store_id=CHI02", "category=dairy")]
    assert cooler["relative_change"] < -0.6 and cooler["support"] == 0.05
    promo = drv[("category=produce", "channel=pickup")]
    assert promo["change"] > 0 and 0.3 < promo["relative_change"] < 0.5
    names = [r["contributor"] for r in dr.python_drivers()[:4]]
    assert ["store_id=CHI02", "category=dairy"] in names and ["category=dairy"] in names
    # nothing below min_support and no 3-way segments
    assert all(r["support"] >= dr.MIN_SUPPORT and len(r["contributor"]) <= 2 for r in drv.values())
    total = drv[("all",)]
    assert abs(sum(r["change"] for k, r in drv.items() if len(k) == 1 and k[0].startswith("store_id"))
               - total["change"]) < 0.05


def test_sql_shape():
    q = dr.driver_sql()
    assert "input => TABLE(input)" in q and "is_test => 'is_test'" in q and "metric => 'sales_usd'" in q
    assert "ARRAY('store_id', 'category', 'channel')" in q and q.count("),\n") >= 559


class FakeApi:
    def __init__(self, data=None, error=None):
        self.data, self.error, self.sql = data, error, []

    def __call__(self, method, path, body=None):
        if path == "/api/2.0/sql/warehouses":
            return {"warehouses": [{"id": "abc", "enable_serverless_compute": True}]}
        self.sql.append(body["statement"])
        if self.error:
            return {"statement_id": "s", "status": {"state": "FAILED", "error": {"message": self.error}}}
        return {"statement_id": "s", "status": {"state": "SUCCEEDED"}, "result": {"data_array": self.data}}


def _cloud_rows(drv, change_delta=0.0):
    return [[json.dumps(r["contributor"]), str(r["metric_control"]), str(r["metric_test"]),
             str(r["change"] + (change_delta if i == 0 else 0)), str(r["relative_change"]), str(r["support"])]
            for i, r in enumerate(drv)]


def test_cloud_match(capsys):
    assert dr.run_databricks(FakeApi(_cloud_rows(dr.python_drivers()))) == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "category=dairy" in out


def test_cloud_mismatch(capsys):
    assert dr.run_databricks(FakeApi(_cloud_rows(dr.python_drivers(), change_delta=-50))) == 1
    assert "::error" in capsys.readouterr().out


def test_cloud_refused_is_warning(capsys):
    api = FakeApi(error="The request could not be processed by the warehouse.")
    assert dr.run_databricks(api) == 0
    assert "::warning" in capsys.readouterr().out
    api = FakeApi(error="[UNRESOLVED_ROUTINE] Cannot resolve routine `ai_top_drivers`")
    assert dr.run_databricks(api) == 0
    assert "Predictive AI Functions" in capsys.readouterr().out


def test_cloud_other_error_fails(capsys):
    assert dr.run_databricks(FakeApi(error="PARSE_SYNTAX_ERROR near 'input'")) == 1
    assert "::error" in capsys.readouterr().out
