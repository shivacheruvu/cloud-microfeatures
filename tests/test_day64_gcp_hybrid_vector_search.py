"""Day 64 Google Cloud: the brand catalog is a Latin square (each brand once per aisle, never in the embedded text),
the DuckDB and Python answer keys agree, the SQL is safe and shaped as cloud.sh expects (8 semantic + 8 hybrid single
searches), and the check step passes a good hybrid run, warns on a partial one and fails a run where the lexical part
did nothing or rows are missing. No credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-64-hybrid-brand-search"
spec = importlib.util.spec_from_file_location("brand_search64", FEATURE / "brand_search.py")
bs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bs)
KEY = bs.reference()


def test_catalog_is_a_latin_square():
    prods = bs.products()
    assert len(prods) == 16 and len({p["sku"] for p in prods}) == 16
    for cat in bs.CATEGORIES:
        aisle = [p for p in prods if p["category"] == cat]
        assert sorted(p["brand"] for p in aisle) == sorted(bs.BRANDS)
        assert len({p["name"] for p in aisle}) == 4
    for brand in bs.BRANDS:   # a brand never sells the same kind of item in two aisles' positions
        names = [p["name"] for p in prods if p["brand"] == brand]
        assert len(set(names)) == 4
        assert all(brand.lower() not in (p["name"] + p["description"]).lower() for p in prods)


def test_answer_keys_agree_and_result_json():
    assert bs.duckdb_answer_key() == KEY
    assert len(set(KEY.values())) == len(bs.QUERIES)          # 8 different target products
    assert sorted(b for _, _, b, _ in bs.QUERIES) == sorted(bs.BRANDS * 2)
    saved = json.loads((FEATURE / "result.json").read_text())
    local = bs.run_local()
    assert {k: saved[k] for k in local} == local


def test_sql_shape_and_safety():
    assert bs.sql_setup("mf_day64_1").startswith("--")
    assert "model => 'embeddinggemma-300m'" in bs.sql_setup("mf_day64_1")
    assert bs.sql_setup("mf_day64_1").count("STRUCT('") == 16
    emb = {q[0]: [0.1, 0.2, 0.3] for q in bs.QUERIES}
    q = bs.sql_search("mf_day64_1", emb)
    assert q.startswith("--") and q.count("VECTOR_SEARCH(") == 16 and q.count("UNION ALL") == 15
    assert q.count("lexical_search_columns => ['brand']") == 8
    assert "lexical_search_query_value => 'Pinecrest'" in q and "top_k => 2" in q
    with pytest.raises(ValueError):
        bs.sql_setup("x; DROP TABLE y")
    with pytest.raises(ValueError):
        bs._q("it's")
    with pytest.raises(ValueError):
        bs.sql_search("ds", {**emb, "q1": []})


def _rows(hybrid_hit=lambda q: True, semantic_hit=lambda q: False, drop=None, null_lexical=False):
    prods = bs.products()
    rows = []
    for qid, cat, brand, _ in bs.QUERIES:
        others = [p["sku"] for p in prods if p["category"] == cat and p["sku"] != KEY[qid]]
        for mode, hit in (("semantic", semantic_hit), ("hybrid", hybrid_hit)):
            skus = [KEY[qid], others[0]] if hit(qid) else others[:2]
            for i, sku in enumerate(skus):
                d = None if (null_lexical and mode == "hybrid" and sku == KEY[qid]) else str(0.2 + 0.1 * i)
                rows.append({"qid": qid, "mode": mode, "sku": sku, "distance": d})
    return [r for r in rows if not (drop and (r["qid"], r["mode"]) == drop)]


def test_check_good_and_partial_runs():
    errors, warnings, s = bs.check(_rows())
    assert errors == [] and warnings == []
    assert (s["hybrid_brand_in_top2"], s["semantic_brand_in_top2"], s["hybrid_rows_in_right_aisle"]) == (8, 0, 16)
    errors, warnings, s = bs.check(_rows(hybrid_hit=lambda q: q != "q3", null_lexical=True))
    assert errors == [] and len(warnings) == 1 and s["hybrid_missed"] == ["q3"]
    assert s["hybrid_rows_without_distance"] == 7 and s["hybrid_brand_first_by_distance"] == 0


def test_check_failures():
    errors, _, _ = bs.check(_rows(hybrid_hit=lambda q: False))
    assert any("no effect" in e for e in errors)
    errors, _, _ = bs.check(_rows(drop=("q5", "hybrid")))
    assert any("q5/hybrid: 0 rows" in e for e in errors)
    errors, _, _ = bs.check(_rows() + [{"qid": "q1", "mode": "hybrid", "sku": "ZZ-9", "distance": "0.1"}])
    assert any("unknown sku" in e for e in errors)


def test_embeddings_and_cli(tmp_path, capsys):
    good = [{"qid": q[0], "e": ["0.1", "0.2"], "n_products": "16", "empty_products": "0"} for q in bs.QUERIES]
    emb, errors = bs.query_embeddings(good)
    assert errors == [] and emb["q1"] == ["0.1", "0.2"]
    _, errors = bs.query_embeddings(good[:7])
    assert errors
    _, errors = bs.query_embeddings([{**r, "empty_products": "2"} for r in good])
    assert any("without an embedding" in e for e in errors)
    out = tmp_path / "search.json"
    out.write_text("WARNING: --scopes ignored\n" + json.dumps(_rows()))
    assert bs.main(["--check", str(out)]) == 0
    assert "::notice title=Google Cloud day 64::" in capsys.readouterr().out
    out.write_text(json.dumps(_rows(hybrid_hit=lambda q: False)))
    assert bs.main(["--check", str(out)]) == 1
