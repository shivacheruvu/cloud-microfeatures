"""Day 63 Databricks: per-drop dedup and per-drop store totals that streaming_batch_id() should give (pure Python and
DuckDB agree after every drop), retries inside a drop removed and the late resend across drops kept, the pipeline SQL
uses the function as the DISTINCT / GROUP BY key, and the cloud mapping and comparison work (no cloud)."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-63-pos-drop-dedup-batch-id"
spec = importlib.util.spec_from_file_location("pos_drops_day63", FEATURE / "pos_drops.py")
pd63 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pd63)

STATES = pd63.run_local()


def test_duckdb_matches_python_every_drop():
    for i in range(len(pd63.DROPS)):
        assert pd63.duckdb_state(i) == pd63.reference(i)
    assert [len(d) for d, _ in STATES] == [6, 11, 13]


def test_dedup_is_per_drop_only():
    dedup, totals = STATES[-1]
    s = pd63.summarise(STATES)
    assert s["raw_rows"] == 18 and s["rows_after_per_drop_dedup"] == 13 and s["retries_removed_within_drops"] == 5
    assert s["late_resends_kept"] == ["S1-0003"]                     # in drops 1 and 2: stateless, so both kept
    assert [r[0] for r in dedup if r[3] == "S1-0003"] == [1, 2]
    assert [r for r in dedup if r[3] == "S1-0006"] == [(3, "S1", "R1", "S1-0006", "4011", 5, 59)]   # 3 uploads, 1 row
    assert (3, "S1", 4, 2, 3 * 5 * 59 + 479) == next(t for t in totals if t[0] == 3)


def test_result_json_matches():
    saved = json.loads((FEATURE / "result.json").read_text())
    assert {k: saved[k] for k in pd63.summarise(STATES)} == pd63.summarise(STATES)


def test_pipeline_sql_uses_batch_id_as_key():
    sql = pd63.pipeline_sql("main.cmf_day63_scratch.pos_drops")
    assert "{source}" not in sql and sql.count("FROM STREAM(main.cmf_day63_scratch.pos_drops)") == 2
    assert "SELECT DISTINCT\n  streaming_batch_id() AS batch_id" in sql
    assert "GROUP BY streaming_batch_id(), store_id" in sql
    assert sql.count("CREATE STREAMING TABLE") == 2


def test_by_rank_and_compare():
    # the Statement Execution API returns strings; batch IDs 4, 5, 6 (e.g. after a retried batch) map to drops 1-3
    local_dedup, local_totals = STATES[-1]
    raw = [[str(r[0] + 3)] + [str(v) for v in r[1:]] for r in local_dedup]
    assert pd63.by_rank(raw, pd63.DEDUP_INT_COLS) == local_dedup
    raw_t = [[str(r[0] - 1)] + [str(v) for v in r[1:]] for r in local_totals]
    assert pd63.by_rank(raw_t, pd63.TOTALS_INT_COLS) == local_totals
    assert pd63.by_rank(raw, pd63.DEDUP_INT_COLS)[0][4] == "4011"      # SKUs stay strings, not 4011 the int
    assert pd63.compare(STATES, STATES) == []
    bad = STATES[:2] + [(local_dedup[:-1], local_totals)]
    errors = pd63.compare(bad, STATES)
    assert len(errors) == 1 and errors[0].startswith("drop 3 scans_dedup")


def test_refusal_classifiers_and_redact(monkeypatch):
    assert pd63.compute_refused("404 FEATURE_DISABLED: Triggering new runs ... disabled temporarily")
    assert pd63.compute_refused("The request could not be processed by the warehouse.")
    assert pd63.function_unavailable("[UNRESOLVED_ROUTINE] Cannot resolve routine `streaming_batch_id`")
    assert not pd63.function_unavailable("TABLE_OR_VIEW_NOT_FOUND")
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc-example.cloud.databricks.com")
    assert pd63._redact("dbc-example.cloud.databricks.com a@b.com 12345678") == "<host> <user> <id>"
