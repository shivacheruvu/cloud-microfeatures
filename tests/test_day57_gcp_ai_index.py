"""Day 57 Google Cloud: CREATE AI INDEX aisle finder. Answer key and baseline in result.json, the DDL (no embedding
column, no model, index on description with an AUTO COLUMNS fallback), the AI.SEARCH form (no column argument), the
coverage poll and the search check, all without cloud credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-57-aisle-finder-ai-index"
spec = importlib.util.spec_from_file_location("ai_index57", FEATURE / "ai_index.py")
ai = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ai)


def test_result_json_matches():
    saved = json.loads((FEATURE / "result.json").read_text())
    s = ai.summarise()
    assert {k: saved[k] for k in s} == s
    assert s["products_total"] == 12 and s["queries"] == 9 and s["lexical_correct"] <= 2


def test_answer_key_points_at_real_products():
    skus = {p[0] for p in ai.PRODUCTS + [ai.FRESH]}
    assert all(sku in skus for _, _, sku in ai.QUERIES)
    assert dict((q, s) for q, _, s in ai.QUERIES)[ai.FRESH_QID] == ai.FRESH[0]


def test_ddl_has_no_embedding():
    setup = ai.bigquery_sql("setup", "mf_day57_1")
    assert "CREATE TABLE `mf_day57_1.products` (sku STRING, name STRING, aisle STRING, description STRING);" in setup
    assert "AI.EMBED" not in setup and "GENERATED" not in setup and "cow\\'s milk" in setup and setup.lstrip().startswith("--")
    assert "CREATE AI INDEX products_idx ON `mf_day57_1.products`(description);" in ai.bigquery_sql("index", "mf_day57_1")
    assert "(AUTO COLUMNS);" in ai.bigquery_sql("index_auto", "mf_day57_1")
    assert "INFORMATION_SCHEMA.AI_INDEXES" in ai.bigquery_sql("status", "mf_day57_1")
    assert "DA-1005" in ai.bigquery_sql("fresh", "mf_day57_1")
    with pytest.raises(ValueError):
        ai.bigquery_sql("setup", "x`; DROP")


def test_search_sql():
    q = ai.bigquery_sql("search", "mf_day57_1")
    assert q.count("AI.SEARCH(TABLE `mf_day57_1.products`, '") == len(ai.QUERIES)
    assert "'description', '" not in q and "model =>" not in q and "mode =>" not in q
    assert q.count("top_k => 3)") == len(ai.QUERIES)
    assert ai.bigquery_sql("search_hybrid", "mf_day57_1").count("mode => 'HYBRID')") == len(ai.QUERIES)


def test_status():
    ok = {"index_name": "products_idx", "index_state": "ACTIVE", "coverage_percentage": "100",
          "unindexed_row_count": "0", "total_logical_bytes": "18000", "table_rows": "11"}
    assert ai.check_status([ok], 11)[0] == "done"
    assert ai.check_status([{**ok, "coverage_percentage": "0", "unindexed_row_count": "11"}], 11)[0] == "waiting"
    assert ai.check_status([{**ok, "unindexed_row_count": "1"}], 11)[0] == "waiting"
    assert ai.check_status([], 11)[0] == "waiting"
    assert ai.check_status([ok], 12)[0] == "failed"
    assert ai.check_status([{**ok, "index_state": "PERMANENTLY DISABLED"}], 11)[0] == "failed"


def _rows(top):
    return [{"qid": q, "sku": s, "distance": str(-1 + 0.1 * i), "rnk": str(i + 1)}
            for q, skus in top.items() for i, s in enumerate(skus)]


def test_evaluate_and_compare(tmp_path, capsys):
    perfect = {q: [sku, "PN-6002", "HF-1001"] for q, _, sku in ai.QUERIES}
    e = ai.evaluate(_rows(perfect))
    assert e["errors"] == [] and e["correct"] == 9 and e["fresh_rank"] == 1
    e = ai.evaluate(_rows(dict(perfect, q9=["HF-1001", "PN-6002", "PN-6001"])))
    assert any("late-arriving" in x for x in e["errors"])
    assert any("only 0/9" in x for x in ai.evaluate(_rows({q: ["PN-6002"] for q, _, _ in ai.QUERIES}))["errors"])
    assert any("no hits" in x for x in ai.evaluate(_rows({"q1": ["PN-6001"]}))["errors"])
    p, h = tmp_path / "s.json", tmp_path / "h.json"
    p.write_text("WARNING: scopes\n" + json.dumps(_rows(perfect)))
    h.write_text("")
    assert ai.main(["--compare", str(p), str(h)]) == 0
    assert "9/9" in capsys.readouterr().out
    h.write_text(json.dumps(_rows(dict(perfect, q1=["PN-6002"]))))
    assert ai.main(["--compare", str(p), str(h)]) == 0
    assert "mode => 'HYBRID': 8/9" in capsys.readouterr().out


def test_cloud_sh_cleans_up_and_redacts():
    sh = (FEATURE / "cloud.sh").read_text()
    assert "trap cleanup EXIT" in sh and "bq --quiet rm -r -f -d" in sh
    assert "--maximum_bytes_billed=\"$CAP\"" in sh and "< \"$SQL\"" in sh
    assert "redact" in sh and "GCP_PROJECT_ID" in sh


def test_probe_and_error_prefix(tmp_path):
    q = ai.bigquery_sql("probe", "mf_day57_1")
    assert "AI.SEARCH(TABLE `mf_day57_1.products`, 'dairy-free milk for my coffee', top_k => 3)" in q
    p = tmp_path / "p.json"
    p.write_text(json.dumps([{"sku": "HF-1001"}, {"sku": "FZ-8001"}]))
    assert ai.main(["--probe", str(p)]) == 2
    p.write_text(json.dumps([{"sku": "HF-1001"}, {"sku": "DA-1005"}]))
    assert ai.main(["--probe", str(p)]) == 0
    perfect = {qq: [sku, "PN-6002", "HF-1001"] for qq, _, sku in ai.QUERIES}
    e = ai.evaluate(_rows(dict(perfect, q9=["HF-1001", "FZ-8001", "HF-2002"])))
    assert e["errors"][0] == "8/9 right"                      # the score is reported even when a check fails


def test_cloud_sh_polls_search_for_late_row():
    sh = (FEATURE / "cloud.sh").read_text()
    assert sh.index('wait_indexed 12 "late row"') < sh.index("run_query \"$DIR/probe.json\" probe") \
        < sh.index("run_query \"$DIR/search.json\" search")
