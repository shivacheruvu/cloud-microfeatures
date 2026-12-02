"""Day 57 Databricks: the reference VARIANT functions reproduce the documented examples (set, delete, array append,
pick, try_set), the catalog patches give the expected rows and labels, the SQL is safe and shaped as the Statement
Execution API run expects, and the compare step accepts the API's rows and catches a difference. No credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-57-catalog-variant-patches"
spec = importlib.util.spec_from_file_location("patches57", FEATURE / "patches.py")
vp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vp)


def test_variant_set_docs():
    assert vp.variant_set({"a": 1}, "$.a", 2) == {"a": 2}
    assert vp.variant_set({}, "$.a.b", 1) == {"a": {"b": 1}}
    assert vp.variant_set(["a", "b", "c"], "$[1]", "z") == ["a", "z", "c"]
    assert vp.variant_set(["a", "b", "c"], "$[3]", "z") == ["a", "b", "c", "z"]
    assert vp.variant_set(["a"], "$[3]", "z") == ["a", None, None, "z"]          # padded with variant nulls
    assert vp.variant_set({"a": 1}, "$.b", 2, False) == {"a": 1}
    with pytest.raises(vp.PathTypeMismatch):
        vp.variant_set({"a": 1}, "$.a.b", 2)
    assert vp.try_variant_set({"a": 1}, "$.a.b", 2) is None
    with pytest.raises(vp.InvalidPath):
        vp.variant_set({"a": 1}, "$", 2)


def test_variant_delete_docs():
    assert vp.variant_delete({"a": 1, "b": 2, "c": 3}, "$.a", "$.c") == {"b": 2}
    assert vp.variant_delete([1, 2, 3], "$[1]") == [1, 3]
    assert vp.variant_delete([1, 2, 3], "$[0]", "$[0]") == [3]
    assert vp.variant_delete({"a": 1}, "$.missing", "$.a.b") == {"a": 1}
    assert vp.variant_delete({"a": {"b": 1}}, "$.a.b") == {"a": {}}


def test_variant_array_append_docs():
    assert vp.variant_array_append([1, 2, 3], "$", 4) == [1, 2, 3, 4]
    assert vp.variant_array_append({"a": [1, 2]}, "$.a", 3) == {"a": [1, 2, 3]}
    assert vp.variant_array_append([1], "$", [2, 3]) == [1, [2, 3]]
    assert vp.variant_array_append({"a": 1}, "$.missing", 2) == {"a": 1}
    with pytest.raises(vp.PathTypeMismatch):
        vp.variant_array_append({"a": 1}, "$.a", 2)


def test_variant_pick_docs():
    assert vp.variant_pick({"a": 1, "b": 2, "c": 3}, "$.a", "$.c") == {"a": 1, "c": 3}
    assert vp.variant_pick({"a": {"b": 1, "c": 2}, "d": 3}, "$.a.b") == {"a": {"b": 1}}
    assert vp.variant_pick([10, 20, 30, 40], "$[2]", "$[0]", "$[2]") == [10, 30]
    assert vp.variant_pick({"a": {"b": 1, "c": 2}}, "$.a.b", "$.a") == {"a": {"b": 1, "c": 2}}
    assert vp.variant_pick({"a": {"b": 1}}, "$.a.missing") == {}
    assert vp.variant_pick(5, "$.a") == 5


def test_catalog_patches_and_result_json():
    catalog = vp.load_catalog()
    rows = {r["sku"]: r for r in vp.run_local(catalog)}
    oat = rows["OATMILK-64"]["attrs"]
    assert oat["price"] == {"cents": 479, "unit": "each", "was_cents": 449} and "promo" not in oat
    assert rows["GRANOLA-12"]["attrs"]["allergens"] == ["oats", "peanuts"]
    assert rows["GRANOLA-12"]["attrs"]["tags"][-1] == "recipe-change"
    assert rows["BREAD-WW"]["attrs"]["supplier"] == {"id": "sup-007"}
    assert rows["EGGS-LG-12"]["rejected"] and rows["EGGS-LG-12"]["attrs"] == catalog[3]["attrs"]
    assert rows["YOGURT-GRK"]["attrs"]["tags"] == ["high-protein"] and rows["YOGURT-GRK"]["attrs"]["pack"] == {"count": 4}
    assert rows["BANANA-LB"]["label"] == {"name": "Bananas", "price": {"cents": 59}}
    s = vp.summarise(list(rows.values()), catalog)
    assert (s["skus"], s["patches"], s["rows_changed"], s["patches_rejected"]) == (6, 10, 4, 1)
    saved = json.loads((FEATURE / "result.json").read_text())
    assert {k: saved[k] for k in s} == s


def test_sql_shape():
    q = vp.sql()
    assert q.startswith("--") and q.count("UNION ALL") == 5
    for fn in ("variant_set(", "try_variant_set(", "variant_delete(", "variant_array_append(", "variant_pick("):
        assert fn in q
    assert "coalesce(try_variant_set(" in q and q.count("parse_json('{\"name\"") == 8   # 6 rows; the try_set row repeats its input twice
    with pytest.raises(ValueError):
        vp._lit("Shiva's granola")


def _api_rows(local, docs=None):
    docs = docs if docs is not None else [e for _, e in vp.DOC_EXAMPLES]
    doc_json = json.dumps([json.dumps(d) for d in docs])
    return [[r["sku"], json.dumps(r["attrs"]), json.dumps(r["label"]), "true" if r["rejected"] else "false", doc_json]
            for r in sorted(local, key=lambda r: r["sku"])]


def test_compare_accepts_and_catches():
    local = vp.run_local(vp.load_catalog())
    assert vp.compare(*vp.parse(_api_rows(local)), local) == []
    rows = _api_rows(local)
    rows[0][3] = "true"
    errs = vp.compare(*vp.parse(rows), local)
    assert len(errs) == 1 and rows[0][0] in errs[0]
    bad_docs = [e for _, e in vp.DOC_EXAMPLES]
    bad_docs[2] = [2, 3]
    assert "variant_delete" in vp.compare(*vp.parse(_api_rows(local, bad_docs)), local)[0]
    assert vp.compare(*vp.parse(_api_rows(local)[:-1]), local)[0].startswith("Databricks returned 5")


def test_refusal_classification():
    assert vp.compute_refused("FEATURE_DISABLED: serverless compute")
    assert vp.not_available("[UNRESOLVED_ROUTINE] Cannot resolve routine `variant_set`")
    assert not vp.not_available("syntax error")
