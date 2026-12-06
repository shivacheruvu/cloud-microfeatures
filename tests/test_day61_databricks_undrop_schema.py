"""Day 61 Databricks: the UNDROP SCHEMA recovery planner picks the recorded schema and tables by ID (not by name),
refuses a name conflict or an unrecoverable ID, the setup and snapshot SQL run in DuckDB and give the local
reference, and result.json is current. No credentials."""
import importlib.util
import json
from pathlib import Path

import duckdb
import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-61-staging-schema-undrop"
spec = importlib.util.spec_from_file_location("undrop61", FEATURE / "undrop_schema.py")
us = importlib.util.module_from_spec(spec)
spec.loader.exec_module(us)
RESULT = json.loads((FEATURE / "result.json").read_text())

TODAY, YESTERDAY = "11111111-aaaa-4bbb-8ccc-000000000061", "11111111-aaaa-4bbb-8ccc-000000000060"
DROPPED = [  # SHOW SCHEMAS DROPPED: yesterday's cleanup left a same-name copy, plus an unrelated schema
    {"schema_id": YESTERDAY, "schema_name": "cmf_day61_staging", "catalog_name": "workspace",
     "deleted_at": "2026-12-04T13:02:00Z"},
    {"schema_id": TODAY, "schema_name": "cmf_day61_staging", "catalog_name": "workspace",
     "deleted_at": "2026-12-05T13:02:00Z"},
    {"schema_id": "99999999-0000-4000-8000-000000000001", "schema_name": "cmf_day39", "catalog_name": "workspace"},
]


def test_result_json_is_current():
    assert {k: v for k, v in RESULT.items() if k != "engine"} == us.summarise(us.snapshot_local())


def test_reference_numbers():
    assert RESULT["per_table"]["shelf_prices"] == {"rows": 10, "checksum": 3326, "skus": 6}
    assert RESULT["per_table"]["promo_calendar"] == {"rows": 5, "checksum": 260, "skus": 5}
    assert RESULT["rows"] == 15 and RESULT["tables_after_schema_undrop"] == 0


def test_pick_schema_by_recorded_id_not_name():
    assert us.pick_schema(DROPPED, ["default"], us.SCHEMA, TODAY) == f"UNDROP SCHEMA WITH ID '{TODAY}'"
    assert us.pick_schema(DROPPED, ["default"], us.SCHEMA, YESTERDAY) == f"UNDROP SCHEMA WITH ID '{YESTERDAY}'"


def test_pick_schema_refusals():
    with pytest.raises(us.RecoveryError, match="live schema"):
        us.pick_schema(DROPPED, ["default", us.SCHEMA], us.SCHEMA, TODAY)
    with pytest.raises(us.RecoveryError, match="2 dropped schema"):
        us.pick_schema(DROPPED, [], us.SCHEMA, "00000000-0000-4000-8000-00000000dead")


def test_pick_tables_handles_column_spellings():
    ids = {"shelf_prices": "t-1", "promo_calendar": "t-2"}
    dropped = [{"catalogName": "workspace", "tableName": "shelf_prices", "tableId": "t-1"},
               {"catalogname": "workspace", "tablename": "promo_calendar", "tableid": "t-2"},
               {"tableid": "t-old", "tablename": "shelf_prices"}]          # an older drop with the same name
    assert us.pick_tables(dropped, ids) == ["UNDROP TABLE WITH ID 't-2'", "UNDROP TABLE WITH ID 't-1'"]
    with pytest.raises(us.RecoveryError, match="promo_calendar"):
        us.pick_tables(dropped[:1], ids)


def test_sql_runs_in_duckdb_and_matches_reference():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS workspace")
    stmts = us.setup_sql()
    assert stmts[0].startswith("DROP SCHEMA IF EXISTS workspace.cmf_day61_staging CASCADE")
    assert "COMMENT" in stmts[1]
    con.execute(f"CREATE SCHEMA {us.FULL}")                     # DuckDB has no schema comments
    for s in stmts[2:]:
        con.execute(s)
    cols = ["tbl", "n", "checksum", "skus"]
    rows = [dict(zip(cols, r)) for r in con.execute(us.snapshot_sql()).fetchall()]
    assert us.parse_snapshot(rows) == us.snapshot_local()


def test_redaction_and_refusal_classification():
    assert "<uuid>" in us._redact(f"schema {TODAY} not ready")
    assert us.compute_refused("The request could not be processed by the warehouse")
    assert us.not_available("[PARSE_SYNTAX_ERROR] Syntax error at or near 'UNDROP'")
    assert not us.not_available("UC_UNDROP_RESOURCE_NOT_READY")
