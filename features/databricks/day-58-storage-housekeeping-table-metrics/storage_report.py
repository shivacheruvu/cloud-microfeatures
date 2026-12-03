"""Day 58 (Databricks): weekly storage housekeeping for the grocery lakehouse from the **table metrics history system
table** `system.storage.table_metrics_history` (generally available, Databricks platform release notes, 2026-11-25).

The system table gets one row per Unity Catalog managed table, materialized view and streaming table per day:
`active_bytes`, `active_files`, `vacuumable_bytes`, `time_travel_bytes`, `predictive_optimization_enabled`,
`table_dropped_time` and more. One query turns the latest day into a to-do list per live table:

  OPTIMIZE             100+ active files averaging under 16 MB (small files from streaming or frequent appends)
  VACUUM               vacuumable bytes over 25% of active bytes and predictive optimization off
  SHORTEN TIME TRAVEL  time-travel bytes larger than the table itself (frequent MERGE / overwrite)

plus size, average file size and growth against the snapshot 7 days earlier. Dropped tables are left out.

  python storage_report.py                # local: DuckDB over data/table_metrics_history.csv, writes result.json
  python storage_report.py --sql          # the Databricks SQL on the inlined fixture
  python storage_report.py --databricks   # serverless SQL warehouse via the Statement Execution API (cloud.sh)

Cloud run: (1) the same SQL over the inlined 8-table fixture must equal the local DuckDB run row for row; (2) the SQL
then runs on the real system table for the last 14 days and reports counts only (no table names: logs are public).
A workspace that refuses compute, or a system.storage schema that is not enabled, is a warning.
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
COLS = ["snapshot_date", "table_id", "catalog_name", "schema_name", "table_name", "table_type", "active_bytes",
        "active_files", "vacuumable_bytes", "time_travel_bytes", "predictive_optimization_enabled",
        "table_dropped_time"]
OUT = ["schema_name", "table_name", "table_type", "active_mb", "active_files", "avg_file_mb", "growth_7d_pct",
       "vacuumable_mb", "time_travel_mb", "actions"]
SYSTEM_SOURCE = ("SELECT " + ", ".join(COLS) + " FROM system.storage.table_metrics_history "
                 "WHERE snapshot_date >= date_sub(current_date(), 14)")


def load_fixture() -> list[dict]:
    with open(HERE / "data" / "table_metrics_history.csv", newline="") as f:
        return list(csv.DictReader(f))


def _lit(v: str, col: str) -> str:
    if col == "snapshot_date":
        return f"DATE '{v}'"
    if col == "table_dropped_time":
        return f"TIMESTAMP '{v}'" if v else "CAST(NULL AS TIMESTAMP)"
    if col in ("active_bytes", "active_files", "vacuumable_bytes", "time_travel_bytes"):
        return f"CAST({int(v)} AS BIGINT)"
    if col == "predictive_optimization_enabled":
        return {"true": "TRUE", "false": "FALSE"}[v]
    if not re.fullmatch(r"[A-Za-z0-9_]+", v):
        raise ValueError(f"unsafe fixture value {v!r}")
    return f"'{v}'"


def fixture_source(rows: list[dict]) -> str:
    values = ",\n    ".join("(" + ", ".join(_lit(r[c], c) for c in COLS) + ")" for r in rows)
    return f"SELECT * FROM (VALUES\n    {values}\n  ) AS t({', '.join(COLS)})"


def sql(source: str) -> str:
    """Portable SQL (Databricks SQL and DuckDB). `source` yields the system table's columns in COLS."""
    return f"""-- Day 58 Databricks: storage housekeeping from system.storage.table_metrics_history (GA 2026-11-25)
WITH src AS (
  {source}
),
latest AS (SELECT MAX(snapshot_date) AS d FROM src),
cur AS (
  SELECT s.* FROM src AS s JOIN latest AS l ON s.snapshot_date = l.d
  WHERE s.table_dropped_time IS NULL
),
prev AS (
  SELECT s.table_id, s.active_bytes AS bytes_7d_ago
  FROM src AS s JOIN latest AS l ON s.snapshot_date = l.d - 7
)
SELECT
  c.schema_name, c.table_name, c.table_type,
  ROUND(c.active_bytes / 1048576.0, 1) AS active_mb,
  c.active_files,
  ROUND(c.active_bytes / 1048576.0 / GREATEST(c.active_files, 1), 2) AS avg_file_mb,
  ROUND(100.0 * (c.active_bytes - p.bytes_7d_ago) / NULLIF(p.bytes_7d_ago, 0), 1) AS growth_7d_pct,
  ROUND(COALESCE(c.vacuumable_bytes, 0) / 1048576.0, 1) AS vacuumable_mb,
  ROUND(COALESCE(c.time_travel_bytes, 0) / 1048576.0, 1) AS time_travel_mb,
  COALESCE(NULLIF(concat_ws(', ',
    CASE WHEN c.active_files >= 100 AND c.active_bytes < 16 * 1048576 * c.active_files THEN 'OPTIMIZE' END,
    CASE WHEN NOT COALESCE(c.predictive_optimization_enabled, FALSE)
          AND COALESCE(c.vacuumable_bytes, 0) > 0.25 * c.active_bytes THEN 'VACUUM' END,
    CASE WHEN COALESCE(c.time_travel_bytes, 0) > c.active_bytes THEN 'SHORTEN TIME TRAVEL' END
  ), ''), 'OK') AS actions
FROM cur AS c LEFT JOIN prev AS p ON c.table_id = p.table_id
ORDER BY c.active_bytes DESC, c.table_name
"""


def run_local(rows: list[dict] | None = None) -> list[dict]:
    import duckdb
    con = duckdb.connect()
    out = con.execute(sql(fixture_source(rows or load_fixture()))).fetchall()
    return [_row(list(r)) for r in out]


def _num(v):
    return None if v is None else float(v)


def _row(r: list) -> dict:
    d = dict(zip(OUT, r))
    for k in ("active_mb", "avg_file_mb", "growth_7d_pct", "vacuumable_mb", "time_travel_mb"):
        d[k] = _num(d[k])
    d["active_files"] = int(d["active_files"])
    return d


def compare(cloud: list[dict], local: list[dict]) -> list[str]:
    errors = []
    if len(cloud) != len(local):
        errors.append(f"{len(cloud)} rows in the cloud, {len(local)} locally")
    for c, l in zip(cloud, local):
        for k in OUT:
            a, b = c[k], l[k]
            same = (a is None and b is None) or (isinstance(b, float) and a is not None and abs(a - b) <= 0.051) \
                or a == b
            if not same:
                errors.append(f"{l['table_name']}.{k}: cloud {a} local {b}")
    return errors


def summarise(rows: list[dict]) -> dict:
    acts = {"OPTIMIZE": 0, "VACUUM": 0, "SHORTEN TIME TRAVEL": 0}
    for r in rows:
        for a in r["actions"].split(", "):
            if a in acts:
                acts[a] += 1
    return {"live_tables": len(rows),
            "active_mb": round(sum(r["active_mb"] for r in rows), 1),
            "reclaimable_vacuum_mb": round(sum(r["vacuumable_mb"] for r in rows if "VACUUM" in r["actions"]), 1),
            "tables_ok": sum(r["actions"] == "OK" for r in rows),
            "optimize": acts["OPTIMIZE"], "vacuum": acts["VACUUM"],
            "shorten_time_travel": acts["SHORTEN TIME TRAVEL"]}


# ---- cloud (Statement Execution API) ---------------------------------------------------------------------------

def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<user>", text)
    return re.sub(r"\b\d{7,}\b", "<id>", text)


class Refused(Exception):
    pass


def _api(method: str, path: str, body: dict | None = None) -> dict:
    host = os.environ["DATABRICKS_HOST"].rstrip("/")
    if not host.startswith("https://"):
        host = "https://" + host
    req = urllib.request.Request(host + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {os.environ['DATABRICKS_TOKEN']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise Refused(f"{method} {path.split('?')[0]} {e.code}: {e.read()[:300].decode(errors='replace')}")


def statement(wh: str, text: str) -> list[list]:
    res = _api("POST", "/api/2.0/sql/statements",
               {"warehouse_id": wh, "statement": text, "wait_timeout": "50s", "on_wait_timeout": "CONTINUE"})
    for _ in range(60):  # up to ~5 more minutes for a warehouse start
        if res["status"]["state"] not in ("PENDING", "RUNNING"):
            break
        time.sleep(5)
        res = _api("GET", f"/api/2.0/sql/statements/{res['statement_id']}")
    if res["status"]["state"] != "SUCCEEDED":
        msg = res["status"].get("error", {}).get("message", "")
        raise RuntimeError(f"{res['status']['state']}: {msg[:450]}".replace("\n", " "))
    return res.get("result", {}).get("data_array", []) or []


def compute_refused(text: str) -> bool:
    t = text.lower()
    return ("feature_disabled" in t or "not active" in t or "cancelled" in t
            or "could not be processed by the warehouse" in t)


def system_table_missing(text: str) -> bool:
    t = text.lower()
    return "table_metrics_history" in t or "table_or_view_not_found" in t or "system.storage" in t \
        or "insufficient_permissions" in t or "schema_not_found" in t


def run_databricks() -> int:
    title = "Databricks day 58"
    local = run_local()
    try:
        whs = _api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={title}::no SQL warehouse in the workspace")
            return 1
        wh = next((w for w in whs if w.get("enable_serverless_compute")), whs[0])["id"]
        cloud = [_row(r) for r in statement(wh, sql(fixture_source(load_fixture())))]
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={title}::the workspace refused ({msg[:300]}); the storage report was checked "
                  "against the local DuckDB run only")
            return 0
        print(f"::error title={title} failed::{msg[:700]}")
        return 1
    errors = compare(cloud, local)
    if errors:
        print(f"::error title={title} differs from local::{_redact('; '.join(errors))[:900]}")
        return 1
    s = summarise(cloud)
    print(f"::notice title={title} fixture::8-table fixture equals local DuckDB: {s['live_tables']} live tables, "
          f"OPTIMIZE {s['optimize']}, VACUUM {s['vacuum']} ({s['reclaimable_vacuum_mb']} MB), shorten time travel "
          f"{s['shorten_time_travel']}, OK {s['tables_ok']}")
    try:
        real = summarise([_row(r) for r in statement(wh, sql(SYSTEM_SOURCE))])
        print(f"::notice title={title} system table::system.storage.table_metrics_history (latest day): "
              + json.dumps(real, separators=(",", ":")))
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        kind = "is not readable here" if system_table_missing(msg) else "query failed"
        print(f"::warning title={title} system table::system.storage.table_metrics_history {kind} ({msg[:300]})")
    return 0


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else "--local"
    if mode == "--sql":
        print(sql(fixture_source(load_fixture())), end="")
        return 0
    if mode == "--databricks":
        return run_databricks()
    rows = run_local()
    res = {"engine": "DuckDB over the fixture (local) / serverless SQL warehouse on system.storage."
                     "table_metrics_history (cloud)",
           "snapshot_days": 8, "fixture_tables": 8, **summarise(rows), "report": rows}
    res["headline"] = (f"{res['live_tables']} live grocery tables: OPTIMIZE {res['optimize']}, VACUUM {res['vacuum']} "
                       f"({res['reclaimable_vacuum_mb']} MB reclaimable), shorten time travel "
                       f"{res['shorten_time_travel']}, OK {res['tables_ok']}")
    (HERE / "result.json").write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
