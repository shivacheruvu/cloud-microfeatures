"""Day 59 (Databricks): a statement-timeout guardrail per SQL warehouse, sized from query history, for the
**warehouse-level `statement_timeout`** setting (generally available, Databricks platform release notes, 2026-11-20).

`statement_timeout` is a field of the Create / Update SQL warehouse APIs (seconds, 0-172800; 0 removes it). Every
statement on that warehouse is cancelled after that long unless the session sets its own STATEMENT_TIMEOUT
(session > warehouse > workspace). One portable SQL query over query history picks a value per warehouse:

  timeout = 3 x the p95 runtime of FINISHED statements, rounded up to whole minutes, clamped to 5 min .. 2 h

and shows what it would have done in the window: runaway statements cut (any status), FINISHED statements that would
have been cut (should be 0) and warehouse minutes saved.

  python timeout_plan.py                # local: DuckDB over data/query_history.csv, writes result.json
  python timeout_plan.py --sql          # the Databricks SQL on the inlined fixture
  python timeout_plan.py --databricks   # cloud.sh: warehouses API + serverless SQL warehouse

Cloud run: (1) reads every warehouse's `statement_timeout` from the SQL warehouses API (the new field; read-only,
values only, no IDs or names: logs are public); (2) runs the plan over the inlined fixture and requires it to equal the
local DuckDB run; (3) runs it over system.query.history for the last 30 days and reports counts only. A workspace that
refuses compute, or an unreadable system.query schema, is a warning. Nothing is changed: applying the timeout is left
to the warehouse owner (see README).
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
COLS = ["statement_id", "warehouse_id", "statement_type", "execution_status", "start_time", "total_duration_ms"]
OUT = ["warehouse_id", "statements", "finished", "p95_s", "max_min", "timeout_s", "runaways_cut",
       "finished_cut", "minutes_saved"]
MIN_TIMEOUT_S, MAX_TIMEOUT_S, MAX_API_TIMEOUT_S = 300, 7200, 172800
SYSTEM_SOURCE = ("SELECT statement_id, compute.warehouse_id AS warehouse_id, statement_type, execution_status, "
                 "start_time, total_duration_ms FROM system.query.history "
                 "WHERE start_time >= date_sub(current_date(), 30) AND compute.warehouse_id IS NOT NULL")


def load_fixture() -> list[dict]:
    with open(HERE / "data" / "query_history.csv", newline="") as f:
        return list(csv.DictReader(f))


def _lit(v: str, col: str) -> str:
    if col == "start_time":
        if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", v):
            raise ValueError(f"bad timestamp {v!r}")
        return f"TIMESTAMP '{v}'"
    if col == "total_duration_ms":
        return f"CAST({int(v)} AS BIGINT)"
    if not re.fullmatch(r"[A-Za-z0-9_]+", v):
        raise ValueError(f"unsafe fixture value {v!r}")
    return f"'{v}'"


def fixture_source(rows: list[dict]) -> str:
    values = ",\n    ".join("(" + ", ".join(_lit(r[c], c) for c in COLS) + ")" for r in rows)
    return f"SELECT * FROM (VALUES\n    {values}\n  ) AS t({', '.join(COLS)})"


def sql(source: str) -> str:
    """Portable SQL (Databricks SQL and DuckDB). `source` yields COLS (query history, warehouse_id flattened)."""
    return f"""-- Day 59 Databricks: statement_timeout per SQL warehouse from query history (GA 2026-11-20)
WITH src AS (
  {source}
),
p95 AS (
  SELECT warehouse_id,
         percentile_cont(0.95) WITHIN GROUP (ORDER BY total_duration_ms) AS p95_ms
  FROM src WHERE execution_status = 'FINISHED'
  GROUP BY warehouse_id
),
plan AS (
  SELECT warehouse_id, p95_ms,
         CAST(LEAST(GREATEST(CEIL(3 * p95_ms / 60000.0) * 60, {MIN_TIMEOUT_S}), {MAX_TIMEOUT_S}) AS BIGINT) AS timeout_s
  FROM p95
)
SELECT
  s.warehouse_id,
  COUNT(*) AS statements,
  SUM(CASE WHEN s.execution_status = 'FINISHED' THEN 1 ELSE 0 END) AS finished,
  ROUND(MAX(p.p95_ms) / 1000.0, 1) AS p95_s,
  ROUND(MAX(s.total_duration_ms) / 60000.0, 1) AS max_min,
  MAX(p.timeout_s) AS timeout_s,
  SUM(CASE WHEN s.total_duration_ms > p.timeout_s * 1000 THEN 1 ELSE 0 END) AS runaways_cut,
  SUM(CASE WHEN s.total_duration_ms > p.timeout_s * 1000 AND s.execution_status = 'FINISHED' THEN 1 ELSE 0 END)
    AS finished_cut,
  ROUND(SUM(CASE WHEN s.total_duration_ms > p.timeout_s * 1000
                 THEN (s.total_duration_ms - p.timeout_s * 1000) / 60000.0 ELSE 0 END), 1) AS minutes_saved
FROM src AS s JOIN plan AS p ON s.warehouse_id = p.warehouse_id
GROUP BY s.warehouse_id
ORDER BY minutes_saved DESC, s.warehouse_id
"""


def _row(r: list) -> dict:
    d = dict(zip(OUT, r))
    for k in ("statements", "finished", "timeout_s", "runaways_cut", "finished_cut"):
        d[k] = int(d[k])
    for k in ("p95_s", "max_min", "minutes_saved"):
        d[k] = float(d[k])
    return d


def run_local(rows: list[dict] | None = None) -> list[dict]:
    import duckdb
    out = duckdb.connect().execute(sql(fixture_source(rows or load_fixture()))).fetchall()
    return [_row(list(r)) for r in out]


def reference(rows: list[dict]) -> list[dict]:
    """Pure-Python version of the same plan (checks the SQL in the tests)."""
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["warehouse_id"], []).append(r)
    out = []
    for wh, rs in by.items():
        fin = sorted(int(r["total_duration_ms"]) for r in rs if r["execution_status"] == "FINISHED")
        if not fin:
            continue
        pos = 0.95 * (len(fin) - 1)
        lo = int(pos)
        p95 = fin[lo] + (fin[min(lo + 1, len(fin) - 1)] - fin[lo]) * (pos - lo)
        timeout = min(max(-(-3 * p95 // 60000) * 60, MIN_TIMEOUT_S), MAX_TIMEOUT_S)
        durs = [(int(r["total_duration_ms"]), r["execution_status"]) for r in rs]
        cut = [(d, s) for d, s in durs if d > timeout * 1000]
        out.append({"warehouse_id": wh, "statements": len(rs), "finished": len(fin), "p95_s": round(p95 / 1000, 1),
                    "max_min": round(max(d for d, _ in durs) / 60000, 1), "timeout_s": int(timeout),
                    "runaways_cut": len(cut), "finished_cut": sum(s == "FINISHED" for _, s in cut),
                    "minutes_saved": round(sum((d - timeout * 1000) / 60000 for d, _ in cut), 1)})
    return sorted(out, key=lambda d: (-d["minutes_saved"], d["warehouse_id"]))


def compare(cloud: list[dict], local: list[dict]) -> list[str]:
    errors = []
    if len(cloud) != len(local):
        errors.append(f"{len(cloud)} rows in the cloud, {len(local)} locally")
    for c, l in zip(cloud, local):
        for k in OUT:
            a, b = c[k], l[k]
            if not (a == b or (isinstance(b, float) and abs(a - b) <= 0.051)):
                errors.append(f"{l['warehouse_id']}.{k}: cloud {a} local {b}")
    return errors


def summarise(rows: list[dict]) -> dict:
    return {"warehouses": len(rows), "statements": sum(r["statements"] for r in rows),
            "runaways_cut": sum(r["runaways_cut"] for r in rows),
            "finished_cut": sum(r["finished_cut"] for r in rows),
            "minutes_saved": round(sum(r["minutes_saved"] for r in rows), 1),
            "timeouts_s": sorted(r["timeout_s"] for r in rows)}


def describe_timeouts(warehouses: list[dict]) -> dict:
    """Values only: how many warehouses have a warehouse-level statement_timeout, and which values."""
    vals = []
    for w in warehouses:
        v = w.get("statement_timeout")
        try:
            vals.append(int(v) if v is not None else 0)
        except (TypeError, ValueError):
            vals.append(-1)
    bad = [v for v in vals if v < 0 or v > MAX_API_TIMEOUT_S]
    return {"warehouses": len(vals), "with_timeout": sum(0 < v <= MAX_API_TIMEOUT_S for v in vals),
            "unset": sum(v == 0 for v in vals), "invalid": len(bad),
            "values_s": sorted(v for v in vals if v > 0)}


# ---- cloud (SQL warehouses API + Statement Execution API) ------------------------------------------------------
def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<user>", text)
    text = re.sub(r"\b[0-9a-f]{16}\b", "<warehouse>", text)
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
    for _ in range(60):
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


def run_databricks() -> int:
    title = "Databricks day 59"
    local = run_local()
    try:
        whs = _api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
    except Refused as e:
        print(f"::error title={title} warehouses API failed::{_redact(str(e))[:700]}")
        return 1
    if not whs:
        print(f"::error title={title}::no SQL warehouse in the workspace")
        return 1
    t = describe_timeouts(whs)
    print(f"::notice title={title} statement_timeout::{t['warehouses']} SQL warehouse(s): warehouse-level "
          f"statement_timeout set on {t['with_timeout']}, unset on {t['unset']}"
          + (f", values {t['values_s']} s" if t["values_s"] else "")
          + f"; fixture plan recommends {sorted({r['timeout_s'] for r in local})} s")
    if t["invalid"]:
        print(f"::error title={title}::{t['invalid']} warehouse(s) report a statement_timeout outside 0..172800")
        return 1
    wh = next((w for w in whs if w.get("enable_serverless_compute")), whs[0])["id"]
    try:
        cloud = [_row(r) for r in statement(wh, sql(fixture_source(load_fixture())))]
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={title}::the workspace refused compute ({msg[:300]}); the timeout plan was "
                  "checked against the local DuckDB run only")
            return 0
        print(f"::error title={title} failed::{msg[:700]}")
        return 1
    errors = compare(cloud, local)
    if errors:
        print(f"::error title={title} differs from local::{_redact('; '.join(errors))[:900]}")
        return 1
    s = summarise(cloud)
    print(f"::notice title={title} fixture::plan equals local DuckDB: timeouts {s['timeouts_s']} s, "
          f"{s['runaways_cut']} runaways cut, {s['finished_cut']} finished statements cut, "
          f"{s['minutes_saved']} warehouse minutes saved")
    try:
        real = summarise([_row(r) for r in statement(wh, sql(SYSTEM_SOURCE))])
        print(f"::notice title={title} query history::last 30 days: " + json.dumps(real, separators=(",", ":")))
    except (Refused, RuntimeError) as e:
        print(f"::warning title={title} query history::system.query.history query failed ({_redact(str(e))[:300]})")
    return 0


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else "--local"
    if mode == "--sql":
        print(sql(fixture_source(load_fixture())), end="")
        return 0
    if mode == "--databricks":
        return run_databricks()
    rows = run_local()
    res = {"engine": "DuckDB over the fixture (local) / SQL warehouses API + serverless SQL warehouse on "
                     "system.query.history (cloud)",
           "fixture_statements": len(load_fixture()), **summarise(rows), "plan": rows}
    res["headline"] = (f"statement_timeout per warehouse {res['timeouts_s']} s: {res['runaways_cut']} runaway "
                       f"statements cut, {res['finished_cut']} finished ones touched, {res['minutes_saved']} "
                       f"warehouse minutes saved in 4 weeks")
    (HERE / "result.json").write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
