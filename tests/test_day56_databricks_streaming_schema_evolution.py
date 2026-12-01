"""Day 56 Databricks: schema evolution on streaming tables with ALTER TABLE. The DuckDB reference (same ALTER
statements) must equal the Python reference, the new ids must not fit the old INT column, the SQL must follow the
skill's rules (ALTER TABLE not ALTER STREAMING TABLE, TYPE not SET DATA TYPE, type widening on the table), and the
cloud comparison is checked without credentials."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-56-scan-feed-schema-evolution"
spec = importlib.util.spec_from_file_location("evolve56", FEATURE / "evolve.py")
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def test_local_reference():
    local = p.run_local()
    assert local["rows"] == p.expected_rows() and len(local["rows"]) == 16
    assert local["types"]["scan_id"] == "BIGINT" and local["types"]["channel"] == "VARCHAR"
    assert local["overflow_without_alter"] == 8                    # every new POS id overflows INT
    assert [r[5] for r in local["rows"][:8]] == [None] * 8           # round-1 rows kept, channel NULL
    assert all(r[0] > p.INT_MAX for r in p.ROUND2) and all(r[0] <= p.INT_MAX for r in p.ROUND1)


def test_result_json_matches():
    saved = json.loads((FEATURE / "result.json").read_text())
    s = p.summarise(p.run_local())
    assert {k: saved[k] for k in s} == json.loads(json.dumps(s))
    assert saved["online_orders"] == 4 and saved["online_revenue"] == 41.83


def test_sql_follows_skill_rules():
    q = p.pipeline_sql("main.s.scan_feed")
    assert "FROM STREAM(main.s.scan_feed)" in q and "'delta.enableTypeWidening' = 'true'" in q
    assert "SELECT *" in q                                           # implicit schema: no definition change needed
    ev = p.statements("evolve.sql", source="main.s.scan_feed", target="main.s.scans")
    assert ev == ["ALTER TABLE main.s.scan_feed ADD COLUMN channel STRING COMMENT 'store or online'",
                  "ALTER TABLE main.s.scan_feed ALTER COLUMN scan_id TYPE BIGINT",
                  "ALTER TABLE main.s.scans ADD COLUMN channel STRING COMMENT 'store or online'",
                  "ALTER TABLE main.s.scans ALTER COLUMN scan_id TYPE BIGINT"]
    text = (FEATURE / "evolve.sql").read_text().upper()
    sql_only = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    assert "ALTER STREAMING TABLE" not in sql_only and "SET DATA TYPE" not in sql_only
    assert "DROP COLUMN" not in sql_only and "RENAME COLUMN" not in sql_only   # would need column mapping too
    src = (FEATURE / "evolve.py").read_text()
    assert '"pipelines.externalMetadata.enabled": "true"' in src          # prerequisite for any column operation


def test_values_and_compare():
    assert p._values(p.ROUND2[:1]) == "(20261130000000001, 'north', 'milk-1gal', 1, 3.49, 'store')"
    local = p.run_local()
    cloud = {"rows": list(local["rows"]), "types": {"scan_id": "BIGINT", "channel": "STRING"}}
    assert p.compare(cloud, local) == []
    dup = {"rows": local["rows"] + local["rows"][:8], "types": {"scan_id": "INT", "channel": "STRING"}}
    err = p.compare(dup, local)
    assert len(err) == 2 and "24 rows read, 16 expected" in err[0] and "scan_id is INT" in err[1]


def test_refusal_classes_and_redaction(monkeypatch):
    assert p.compute_refused("FEATURE_DISABLED: jobs") and not p.compute_refused("syntax error")
    assert p.feature_unavailable("[STREAMING_TABLE_OPERATION_NOT_ALLOWED.INVALID_ALTER] To alter the schema")
    assert not p.feature_unavailable("DELTA_MERGE_INCOMPATIBLE_DATATYPE")
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc-example.cloud.databricks.com")
    assert p._redact("dbc-example.cloud.databricks.com a@b.com 12345678 20261130000000001") == \
        "<host> <user> <id> 20261130000000001"
