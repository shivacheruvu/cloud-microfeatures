"""Day 60 Databricks: the variant_insert / try_variant_insert reference follows the documented examples, the supplier
feed fills gaps without overwriting curated values, the generated SQL is well formed, and the cloud comparison
catches drift. No credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-60-supplier-enrichment-variant-insert"
spec = importlib.util.spec_from_file_location("enrich60", FEATURE / "enrich.py")
en = importlib.util.module_from_spec(spec)
spec.loader.exec_module(en)
CATALOG = en.load_catalog()
LOCAL = en.run_local(CATALOG)


def _eval_doc(text):
    """Evaluate a documentation example with the Python reference (tiny parser for the forms used)."""
    fn, rest = text.split("(parse_json('", 1)
    doc, rest = rest.split("'), '", 1)
    path, val = rest.split("', ", 1)
    val = val[:-1]
    if val.startswith("parse_json('"):
        val = json.loads(val[len("parse_json('"):-2])
    elif val.startswith("'"):
        val = val.strip("'")
    else:
        val = int(val)
    f = en.try_variant_insert if fn == "try_variant_insert" else en.variant_insert
    r = f(json.loads(doc), path, val)
    return None if r is en.SQL_NULL else r


@pytest.mark.parametrize("text,expected", en.DOC_EXAMPLES)
def test_doc_examples(text, expected):
    assert _eval_doc(text) == expected


def test_errors():
    with pytest.raises(en.DuplicateKey):
        en.variant_insert({"a": 1}, "$.a", 2)
    with pytest.raises(en.PathTypeMismatch):
        en.variant_insert({"a": [1]}, "$.a.b", 2)
    with pytest.raises(en.InvalidPath):
        en.variant_insert({}, "$", 1)
    with pytest.raises(en.InvalidPath):
        en.try_variant_insert({}, "$", 1)
    assert en.variant_insert(en.SQL_NULL, "$.a", 1) is en.SQL_NULL
    assert en.variant_insert({"a": {}}, "$.a.b[1].c", 1) == {"a": {"b": [None, {"c": 1}]}}


def test_enrichment():
    by = {r["sku"]: r for r in LOCAL}
    assert by["EGGS-12"]["attrs"]["price"]["cents"] == 349 and by["EGGS-12"]["conflicts"] == 1
    assert by["OATMILK-64"]["attrs"]["name"] == "Oat milk 64 oz"
    assert by["GRANOLA-12"]["attrs"]["allergens"] == ["tree nuts", "oats"]
    assert by["GRANOLA-12"]["attrs"]["nutrition"] == {"kcal_per_100g": 452, "sugar_g": 21}
    assert by["BREAD-WW"]["attrs"]["allergens"] == ["wheat"] and by["BREAD-WW"]["attrs"]["shelf_life_days"] == 4
    assert by["BANANA-1KG"]["attrs"]["tags"] == ["fruit", "loose", "fair-trade"]
    assert by["COFFEE-BEANS"]["attrs"]["supplier"] == {"id": "sup-310", "country": "CO"}
    s = en.summarise(LOCAL, CATALOG)
    assert (s["feed_items"], s["inserted"], s["conflicts"], s["rows_enriched"]) == (15, 11, 4, 6)
    assert s["curated_values_overwritten"] == 0


def test_sql_shape():
    text = en.sql(CATALOG)
    assert text.count("SELECT '") == len(CATALOG)
    assert "variant_set" not in text and text.count("to_json(") == 2 + len(en.DOC_EXAMPLES)
    with pytest.raises(ValueError):
        en._lit("it's")


def test_compare():
    docs = [[e for _, e in en.DOC_EXAMPLES]]
    rows = [[r["sku"], json.dumps(r["attrs"]), str(r["conflicts"]),
             json.dumps([json.dumps(e) if e is not None else None for e in docs[0]])] for r in sorted(LOCAL, key=lambda r: r["sku"])]
    cloud, cdocs = en.parse(rows)
    assert en.compare(cloud, cdocs, LOCAL) == []
    bad = json.loads(json.dumps(cloud))
    bad[2]["attrs"]["price"]["cents"] = 399
    assert en.compare(bad, cdocs, LOCAL)
    assert en.compare(cloud[:-1], cdocs, LOCAL)
    assert en.compare(cloud, [[None] * len(en.DOC_EXAMPLES)], LOCAL)


def test_refusal_classification():
    assert en.compute_refused("The request could not be processed by the warehouse.")
    assert en.not_available("[UNRESOLVED_ROUTINE] Cannot resolve routine `try_variant_insert`")
