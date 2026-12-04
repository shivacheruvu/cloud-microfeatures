"""Day 60 Google Cloud: the Databricks source SQL uses the Spark functions the translation must handle, the Python
reference agrees with DuckDB, the workflow request and translation parsing work on a sample response, and the check
accepts good BigQuery rows and catches wrong ones. No credentials."""
import importlib.util
import json
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-60-basket-kpis-sparksql-translation"
spec = importlib.util.spec_from_file_location("translate_check60", FEATURE / "translate_check.py")
tc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tc)
ROWS = tc.load()
EXP = tc.expected(ROWS)

SAMPLE_LITERAL = """-- Translation time: 2026-12-03T15:00:00Z
-- Translation job ID: projects/123456789/locations/us/workflows/abc
CREATE TABLE grocery.scans
(
  store_id STRING, basket_id STRING, scan_ts TIMESTAMP, sku STRING, qty INT64,
  unit_price NUMERIC(10, 2), promo_discount NUMERIC(10, 2), is_void BOOL
)
OPTIONS (description = 'Till scan lines, one row per scanned item');
SELECT
    scans.store_id,
    FORMAT_TIMESTAMP('%Y-%m', scans.scan_ts) AS sales_month,
    count(DISTINCT scans.basket_id) AS baskets,
    sum(scans.qty) AS items,
    ROUND(sum(scans.qty * scans.unit_price - COALESCE(scans.promo_discount, 0)), 2) AS net_sales,
    ROUND(sum(scans.qty * scans.unit_price - COALESCE(scans.promo_discount, 0)) / count(DISTINCT scans.basket_id), 2) AS avg_basket,
    sum(IF(scans.promo_discount IS NOT NULL, 1, 0)) AS promo_lines,
    ARRAY_LENGTH(ARRAY_AGG(DISTINCT scans.sku)) AS distinct_skus
  FROM
    `grocery`.scans
  WHERE NOT scans.is_void
  GROUP BY 1, 2
  ORDER BY store_id, sales_month
;
"""
SAMPLE_WF = {"name": "projects/1/locations/us/workflows/abc", "state": "COMPLETED", "_task_type": "X",
             "tasks": {"basket-kpis": {"taskResult": {"translationTaskResult": {
                 "translatedLiterals": [{"relativePath": "sql/basket_kpis.sql", "literalString": SAMPLE_LITERAL}],
                 "reportLogMessages": [{"severity": "INFO"}]}}}}}


def test_source_sql_is_databricks_dialect():
    sql = tc.source_sql()
    for token in ("USING DELTA", "date_format(", "nvl(", "if(", "size(collect_set(", "DECIMAL(10, 2)"):
        assert token in sql
    stmts = tc.split_statements(tc.strip_comments(sql))
    assert len(stmts) == 2 and stmts[0].startswith("CREATE TABLE") and stmts[1].startswith("SELECT")


def test_fixture_and_local_result():
    assert len(ROWS) == 58 and sum(r["is_void"] for r in ROWS) == 2
    assert len(EXP) == 6
    saved = json.loads((FEATURE / "result.json").read_text())
    res = tc.summarise_local(ROWS)
    assert {k: saved[k] for k in res if k != "headline"} == {k: v for k, v in res.items() if k != "headline"}


def test_reference_matches_duckdb():
    con = duckdb.connect()
    con.execute("CREATE TABLE scans (store_id VARCHAR, basket_id VARCHAR, scan_ts TIMESTAMP, sku VARCHAR, qty INT, "
                "unit_price DECIMAL(10,2), promo_discount DECIMAL(10,2), is_void BOOLEAN)")
    con.executemany("INSERT INTO scans VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [[r[c] for c in tc.COLUMNS] for r in ROWS])
    got = con.execute("""
        SELECT store_id, strftime(scan_ts, '%Y-%m') AS sales_month, count(DISTINCT basket_id), sum(qty),
               round(sum(qty * unit_price - coalesce(promo_discount, 0)), 2),
               round(sum(qty * unit_price - coalesce(promo_discount, 0)) / count(DISTINCT basket_id), 2),
               sum(CASE WHEN promo_discount IS NOT NULL THEN 1 ELSE 0 END), count(DISTINCT sku)
        FROM scans WHERE NOT is_void GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    assert [(e["store_id"], e["sales_month"], e["baskets"], e["items"], e["promo_lines"], e["distinct_skus"])
            for e in EXP] == [(g[0], g[1], g[2], g[3], g[6], g[7]) for g in got]
    for e, g in zip(EXP, got):
        assert abs(e["net_sales"] - Decimal(str(g[4]))) <= Decimal("0.01")
        assert abs(e["avg_basket"] - Decimal(str(g[5]))) <= Decimal("0.01")


def test_workflow_body():
    body = tc.workflow_body("SparkSQL2BigQuery_Translation", "select 1")
    task = body["tasks"]["basket-kpis"]
    assert task["type"] == "SparkSQL2BigQuery_Translation"
    lit = task["translationDetails"]["sourceTargetMapping"][0]["sourceSpec"]["literal"]
    assert lit == {"relativePath": "basket_kpis.sql", "literalString": "select 1"}
    assert task["translationDetails"]["targetReturnLiterals"] == ["sql/basket_kpis.sql"]


def test_parse_and_retarget_translation():
    literal, logs = tc.translated_literal(SAMPLE_WF)
    ddl, query = tc.split_translation(literal)
    assert ddl.startswith("CREATE TABLE") and query.startswith("SELECT")
    ds = "proj-x.mf_day60_1"
    assert "`proj-x.mf_day60_1.scans`" in tc.retarget(ddl, ds)
    q = tc.retarget(query, ds)
    assert "`proj-x.mf_day60_1.scans`" in q and "grocery" not in q
    assert "scans.store_id" in q            # column qualifiers are left alone
    for ref in ("grocery.scans", "`grocery.scans`", "`grocery`.`scans`", "`main`.grocery.scans", "`p.grocery.scans`"):
        assert tc.retarget(f"FROM {ref} AS s", ds) == f"FROM `{ds}.scans` AS s"
    assert "nvl -> COALESCE" in tc.mapped_functions(query)
    assert "size -> ARRAY_LENGTH" in tc.mapped_functions(query)
    with pytest.raises(ValueError):
        tc.split_translation("SELECT 1; SELECT 2")
    with pytest.raises(ValueError):
        tc.translated_literal({"tasks": {}})


def test_insert_sql():
    sql = tc.insert_sql("p.ds", ROWS)
    assert sql.startswith("INSERT INTO `p.ds.scans` (store_id, basket_id, scan_ts")
    assert sql.count("\n(") == len(ROWS) and "NUMERIC '7.99'" in sql and "NULL" in sql


def _bq(rows):
    return [{k: str(v) for k, v in r.items()} for r in rows]


def test_compare(tmp_path, capsys):
    assert tc.compare(_bq(EXP), EXP) == []
    bad = _bq(EXP)
    bad[0]["net_sales"] = str(EXP[0]["net_sales"] + Decimal("0.10"))
    bad[1]["distinct_skus"] = "99"
    assert len(tc.compare(bad, EXP)) == 2
    assert tc.compare(_bq(EXP[1:]), EXP)                       # missing row
    assert tc.compare(list(reversed(_bq(EXP))), EXP)           # wrong order
    (tmp_path / "bq.json").write_text(json.dumps(_bq(EXP)))
    (tmp_path / "wf.json").write_text(json.dumps(SAMPLE_WF))
    assert tc.check(str(tmp_path / "bq.json"), str(tmp_path / "wf.json")) == 0
    assert "::notice title=Google Cloud day 60" in capsys.readouterr().out
    (tmp_path / "bq.json").write_text(json.dumps(bad))
    assert tc.check(str(tmp_path / "bq.json"), str(tmp_path / "wf.json")) == 1
    assert "::error" in capsys.readouterr().out
