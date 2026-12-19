"""Day 75 Google Cloud: the Python and DuckDB answer keys agree and have no near-ties, result.json is current, the SQL
uses the single query syntax (query_value) four times and the batch form once, and the check step passes matching
cloud rows, fails wrong order, wrong distances or a single/batch mismatch. No credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-75-out-of-stock-substitutes"
spec = importlib.util.spec_from_file_location("substitutes75", FEATURE / "substitutes.py")
sb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sb)
KEY = sb.reference()


def test_answer_keys_agree_and_result_json():
    assert sb.same(sb.duckdb_answer_key(), KEY)
    assert sorted(KEY) == sorted(sb.WANTED) and all(len(v) == sb.TOP_K for v in KEY.values())
    assert not set(sb.WANTED) & set(sb.SHELF)
    assert [s for s, _ in KEY["OAT-M"]] == ["SOY-M", "ALM-M", "COC-Y"]
    saved = json.loads((FEATURE / "result.json").read_text())
    local = sb.run_local()
    assert {k: saved[k] for k in local} == local
    assert saved["items_without_a_good_substitute"] == ["VAN-I"]


def test_sql_shape_and_safety():
    assert sb.sql_setup("mf_day75_1").startswith("--")
    assert sb.sql_setup("mf_day75_1").count("STRUCT('") == 20
    single = sb.sql_single("mf_day75_1")
    assert single.startswith("--") and single.count("VECTOR_SEARCH(") == 4 and single.count("query_value => [") == 4
    assert single.count("UNION ALL") == 3 and "top_k => 3" in single and "'COSINE'" in single
    batch = sb.sql_batch("mf_day75_1")
    assert batch.count("VECTOR_SEARCH(") == 1 and "TABLE mf_day75_1.wanted" in batch and "query_value" not in batch
    with pytest.raises(ValueError):
        sb.sql_single("x; DROP TABLE y")
    with pytest.raises(ValueError):
        sb._q("it's")


def _rows(key, shift=0.0, swap=None):
    rows = []
    for w, subs in key.items():
        for i, (s, d) in enumerate(subs):
            rows.append({"wanted": w, "sku": s, "distance": str(d + shift)})
    if swap:
        w = swap
        a = [r for r in rows if r["wanted"] == w]
        a[0]["sku"], a[1]["sku"] = a[1]["sku"], a[0]["sku"]
    return rows


def test_check_passes_and_fails():
    errors, s = sb.check(_rows(KEY), _rows(KEY))
    assert errors == [] and s["matched_local_single"] == 4 and s["matched_local_batch"] == 4
    assert sb.check(_rows(KEY, shift=1e-6), _rows(KEY))[0]                  # distances off
    assert sb.check(_rows(KEY), _rows(KEY, swap="POT-C"))[0]                # order wrong in batch
    assert sb.check(_rows(KEY)[:-1], _rows(KEY))[0]                         # a row missing
    assert sb.check(_rows(KEY) + [{"wanted": "XXX", "sku": "MLK-W", "distance": 0.1}], _rows(KEY))[0]


def test_read_bq_json_skips_warning():
    text = "WARNING: --scopes ...\n" + json.dumps([{"wanted": "OAT-M", "sku": "SOY-M", "distance": 0.1}])
    assert sb.read_bq_json(text)[0]["sku"] == "SOY-M"
