"""Day 58 Google Cloud: the reference flatten reproduces every JSON_FLATTEN documentation example, the eight app
orders give the expected lines and totals (and what the one-level baseline misses), the SQL is safe and shaped as
cloud.sh expects, and the compare step accepts BigQuery's JSON output and catches a difference. No credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-58-basket-lines-json-flatten"
spec = importlib.util.spec_from_file_location("basket_lines58", FEATURE / "basket_lines.py")
bl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bl)


def test_reference_matches_docs_examples():
    f = bl.json_flatten
    assert f(1) == [1]
    assert f([1, 2, None]) == [1, 2, None]
    assert f([[[1]], 2, [3]]) == [1, 2, 3]
    assert f({"a": [[1]]}) == [{"a": [[1]]}]
    assert f(json.loads(bl.DOC_INPUT)) == bl.DOC_OUTPUT
    assert f(None) is None and f([]) == []


def test_orders():
    rows = {r["order_id"]: r for r in bl.run_local(bl.load_orders())}
    assert rows["a103"]["skus"] == ["ICECREAM-VAN", "RICE-JASMINE-5LB", "YOGURT-GRK", "BUTTER-UNS"]
    assert rows["a103"]["one_level_lines"] == 1
    assert rows["a104"]["skus"] == ["BUNDLE-TACO-NIGHT", "LIME"]          # bundle object kept whole
    assert rows["a104"]["total_cents"] == 1299 + 99
    assert (rows["a105"]["flat_elements"], len(rows["a105"]["skus"])) == (4, 2)   # JSON nulls kept, then dropped
    assert rows["a106"]["skus"] == ["WATER-24PK"] and rows["a106"]["one_level_lines"] == 0
    assert rows["a107"]["flat_elements"] == rows["a108"]["flat_elements"] == 0
    s = bl.summarise(list(rows.values()))
    assert (s["basket_lines_json_flatten"], s["basket_lines_one_level"], s["basket_total_usd"]) == (15, 6, 93.66)
    saved = json.loads((FEATURE / "result.json").read_text())
    assert {k: saved[k] for k in s} == s


def test_sql_shape():
    q = bl.sql(bl.load_orders())
    assert q.startswith("--") and q.count("STRUCT('a1") == 8
    assert "JSON_FLATTEN(JSON_QUERY(j, '$.lines'))" in q and "JSON_QUERY_ARRAY(j, '$.lines')" in q
    with pytest.raises(ValueError):
        bl._q("Shiva's cart")


def _bq_rows(local, skus_as_string=False):
    out = []
    for r in local:
        out.append({"order_id": r["order_id"], "flat_elements": str(r["flat_elements"]),
                    "skus": json.dumps(r["skus"]) if skus_as_string else r["skus"],
                    "total_cents": str(r["total_cents"]), "one_level_lines": str(r["one_level_lines"]),
                    "one_level_cents": str(r["one_level_cents"]), "doc_example": '[1,2,3,{"a":4},true]'})
    return out


def test_compare_accepts_and_catches():
    local = bl.run_local(bl.load_orders())
    for as_str in (False, True):
        cloud, docs = bl.parse_cloud(_bq_rows(local, as_str))
        assert bl.compare(cloud, docs, local) == []
    rows = _bq_rows(local)
    rows[2]["skus"] = rows[2]["skus"][:1]
    rows[0]["doc_example"] = "[1,2,3]"
    errs = bl.compare(*bl.parse_cloud(rows), local)
    assert any("a103" in e for e in errs) and any("doc example" in e for e in errs)
    assert bl.compare(*bl.parse_cloud(rows[:-1]), local)[0].startswith("BigQuery returned 7")
