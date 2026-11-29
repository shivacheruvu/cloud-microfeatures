"""Day 54 Databricks: AUTO CDC partial updates (COLUMNS TO UPDATE). The Python reference must equal DuckDB straight
from the feed after each round; the two wrong alternatives must fail where expected; pipeline SQL, the INSERT values
and the cloud comparison are checked without credentials."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-54-catalog-partial-updates"
spec = importlib.util.spec_from_file_location("partial54", FEATURE / "partial.py")
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def test_python_equals_duckdb_each_round():
    tables = p.run_local()
    assert [sorted(t) for t in tables] == [["cranberry", "pie", "stuffing", "turkey"],
                                           ["cranberry", "rolls", "stuffing", "turkey"]]
    r1, r2 = tables
    assert r1["turkey"]["promo_price"] == 0.99 and r1["stuffing"]["price"] == 3.29
    assert r1["stuffing"]["name"] == "Stuffing mix"                          # unlisted column kept
    assert r2["turkey"] == {"name": "Whole turkey", "price": 1.49, "promo_price": None, "aisle": "frozen",
                            "allergen_note": None}                           # explicit NULL applied, rest kept
    assert r2["stuffing"]["allergen_note"] is None and r2["stuffing"]["price"] == 3.29


def test_wrong_alternatives():
    assert "turkey.promo_price" in p.wrong_cells("ignore_nulls")             # promo can't end
    assert "stuffing.allergen_note" in p.wrong_cells("ignore_nulls")
    assert len(p.wrong_cells("ignore_nulls")) == 2
    full = p.wrong_cells("full")
    assert "turkey.name" in full and "cranberry.price" in full and len(full) == 7


def test_result_json_matches():
    saved = json.loads((FEATURE / "result.json").read_text())
    s = p.summarise(p.run_local())
    assert {k: saved[k] for k in s} == json.loads(json.dumps(s))


def test_pipeline_sql_and_values():
    q = p.pipeline_sql("main.s.catalog_feed")
    assert "FROM STREAM(main.s.catalog_feed)" in q and "COLUMNS TO UPDATE updated_columns" in q
    assert q.index("APPLY AS DELETE WHEN") < q.index("SEQUENCE BY")          # clause order the parser needs
    assert "IGNORE NULL UPDATES" not in q.split("CREATE FLOW")[1]             # mutually exclusive
    v = p._values([e for e in p.FEED if e[0] in (8, 11)])
    assert v == ("(8, 'turkey', 'UPSERT', array('promo_price'), NULL, NULL, NULL, NULL, NULL), "
                 "(11, 'pie', 'DELETE', CAST(array() AS ARRAY<STRING>), NULL, NULL, NULL, NULL, NULL)")


def test_compare():
    local = p.run_local()
    assert p.compare(local, local) == []
    bad = json.loads(json.dumps(local))
    bad[1]["turkey"]["promo_price"] = 0.99
    del bad[1]["rolls"]
    err = p.compare(bad, local)
    assert len(err) == 1 and "round 2: 6 of 20 cells differ" in err[0]
    assert p.compare(local[:1], local) == ["1 rounds read, 2 expected"]


def test_refusal_classes_and_redaction(monkeypatch):
    assert p.compute_refused("FEATURE_DISABLED: jobs") and not p.compute_refused("syntax error")
    assert p.feature_unavailable("COLUMNS TO UPDATE is not supported") and not p.feature_unavailable("timeout")
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc-example.cloud.databricks.com")
    assert p._redact("dbc-example.cloud.databricks.com a@b.com 12345678") == "<host> <user> <id>"
