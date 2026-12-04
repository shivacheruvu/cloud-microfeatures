"""Day 59 Databricks: the statement-timeout plan SQL (DuckDB) equals the pure-Python reference, the plan cuts the
runaways and no finished statement, the warehouses-API summary handles set / unset / invalid values, and the cloud
comparison catches a wrong row. No credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-59-statement-timeout-guardrail"
spec = importlib.util.spec_from_file_location("timeout_plan59", FEATURE / "timeout_plan.py")
tp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tp)
ROWS = tp.load_fixture()


def test_sql_equals_python_reference():
    assert tp.run_local(ROWS) == tp.reference(ROWS)


def test_plan():
    plan = {r["warehouse_id"]: r for r in tp.run_local(ROWS)}
    assert plan["wh_analysts"]["runaways_cut"] == 2 and plan["wh_dash"]["runaways_cut"] == 1
    assert plan["wh_etl"]["runaways_cut"] == 0                       # nightly merges keep running
    assert all(r["finished_cut"] == 0 for r in plan.values())
    assert all(tp.MIN_TIMEOUT_S <= r["timeout_s"] <= tp.MAX_TIMEOUT_S and r["timeout_s"] % 60 == 0
               for r in plan.values())
    assert plan["wh_dash"]["timeout_s"] == tp.MIN_TIMEOUT_S          # the floor applies to fast dashboards


def test_result_json_matches():
    saved = json.loads((FEATURE / "result.json").read_text())
    assert saved["plan"] == tp.run_local(ROWS)
    assert {k: saved[k] for k in ("runaways_cut", "finished_cut", "minutes_saved", "timeouts_s")} == \
        {k: v for k, v in tp.summarise(tp.run_local(ROWS)).items() if k in ("runaways_cut", "finished_cut",
                                                                             "minutes_saved", "timeouts_s")}


def test_clamp_upper_bound():
    rows = [{"statement_id": f"s{i}", "warehouse_id": "wh_big", "statement_type": "SELECT",
             "execution_status": "FINISHED", "start_time": "2026-11-03 01:00:00", "total_duration_ms": str(3_600_000)}
            for i in range(5)]
    assert tp.run_local(rows)[0]["timeout_s"] == tp.MAX_TIMEOUT_S == tp.reference(rows)[0]["timeout_s"]


def test_fixture_literals_are_safe():
    assert "TIMESTAMP '2026-11-" in tp.fixture_source(ROWS)
    with pytest.raises(ValueError):
        tp._lit("x'; DROP TABLE t; --", "warehouse_id")
    with pytest.raises(ValueError):
        tp._lit("yesterday", "start_time")


def test_describe_timeouts():
    d = tp.describe_timeouts([{"statement_timeout": 1800}, {}, {"statement_timeout": 0}, {"statement_timeout": "660"}])
    assert d == {"warehouses": 4, "with_timeout": 2, "unset": 2, "invalid": 0, "values_s": [660, 1800]}
    assert tp.describe_timeouts([{"statement_timeout": 999_999}])["invalid"] == 1


def test_compare_and_redact():
    local = tp.run_local(ROWS)
    assert tp.compare(local, local) == []
    bad = [dict(r) for r in local]
    bad[0]["timeout_s"] += 60
    assert len(tp.compare(bad, local)) == 1
    assert tp.compare(local[1:], local)
    assert "<warehouse>" in tp._redact("warehouse 0123456789abcdef refused")
