"""Day 58 Databricks: the storage-housekeeping SQL runs in DuckDB on the table-metrics fixture and gives the expected
to-do list (dropped table left out, predictive optimization respected), the fixture SQL is safe, and the compare step
accepts the Statement Execution API's string rows and catches a difference. No credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-58-storage-housekeeping-table-metrics"
spec = importlib.util.spec_from_file_location("storage_report58", FEATURE / "storage_report.py")
sr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sr)


def test_report():
    rows = {r["table_name"]: r for r in sr.run_local()}
    assert "price_feed_2025" not in rows                       # dropped on 11-28
    assert rows["pos_scans"]["actions"] == "OPTIMIZE" and rows["pos_scans"]["growth_7d_pct"] == 35.0
    assert rows["app_orders_raw"]["actions"] == "VACUUM"
    assert rows["basket_lines"]["actions"] == "SHORTEN TIME TRAVEL"
    assert rows["substitutions"]["actions"] == "OPTIMIZE, VACUUM"
    assert rows["store_inventory"]["actions"] == "OK"         # 90% vacuumable, but predictive optimization is on
    assert rows["catalog_products"]["actions"] == rows["daily_sales"]["actions"] == "OK"
    s = sr.summarise(list(rows.values()))
    assert (s["live_tables"], s["optimize"], s["vacuum"], s["shorten_time_travel"], s["tables_ok"]) == (7, 2, 2, 1, 3)
    saved = json.loads((FEATURE / "result.json").read_text())
    assert {k: saved[k] for k in s} == s


def test_sql_shape():
    q = sr.sql(sr.fixture_source(sr.load_fixture()))
    assert q.startswith("--") and q.count("DATE '2026-") == 61
    assert "system.storage.table_metrics_history" in sr.SYSTEM_SOURCE
    assert all(c in sr.SYSTEM_SOURCE for c in sr.COLS)
    with pytest.raises(ValueError):
        sr._lit("x'; DROP", "table_name")


def test_compare_string_rows():
    local = sr.run_local()
    api = [[None if r[k] is None else str(r[k]) for k in sr.OUT] for r in local]   # data_array is all strings
    assert sr.compare([sr._row(a) for a in api], local) == []
    api[0][9] = "OK"
    assert sr.compare([sr._row(a) for a in api], local)
    assert sr.compare([sr._row(a) for a in api[:-1]], local)


def test_error_classifiers():
    assert sr.compute_refused("The request could not be processed by the warehouse")
    assert sr.system_table_missing("[TABLE_OR_VIEW_NOT_FOUND] system.storage.table_metrics_history")
