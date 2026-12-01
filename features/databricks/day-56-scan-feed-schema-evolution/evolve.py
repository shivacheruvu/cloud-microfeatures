"""Day 56 (Databricks): a checkout-scan streaming table changes its columns without a full refresh, using
**schema evolution on streaming tables with ALTER TABLE** (Beta, Lakeflow Spark Declarative Pipelines).

Round 1: eight in-store scans land in the scan_feed Delta table (scan_id INT, no channel); a pipeline update builds
the `scans` streaming table (SELECT * FROM STREAM(scan_feed)). Then the POS vendor changes two things at once: online
orders arrive with a new `channel` column, and the new POS numbers scans with 64-bit ids that do not fit INT.
evolve.sql adds the column and widens scan_id on the source and on the streaming table with ALTER TABLE. Round 2:
eight more scans land and a normal (not full-refresh) update picks them up.

  python evolve.py --local       # DuckDB reference (same ALTERs) + the "without the ALTER" failure; writes result.json
  python evolve.py --sql         # print pipeline.sql and evolve.sql with names filled in
  python evolve.py --databricks  # GitHub Actions: round 1, ALTER, round 2, compare rows and column types to local

What must match: after round 2, every row of the streaming table (scan_id, store, sku, qty, price, channel) equals
the DuckDB reference, scan_id is BIGINT and channel STRING, round-1 rows are neither lost nor duplicated (their
channel is NULL), and round 2 ran without a full refresh.

Cloud: a scratch schema gets the scan_feed table; a serverless pipeline (PREVIEW channel, development mode, external
metadata on) holds the streaming table. An inactive workspace, or the Beta not being enabled for the workspace
(STREAMING_TABLE_OPERATION_NOT_ALLOWED.INVALID_ALTER), is a warning: the feature was then verified locally only.
Pipeline, workspace folder and schema are deleted on exit. Results go out as ::notice / ::warning / ::error
annotations, redacted.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "cmf_day56_scratch"
PIPELINE_NAME = "cmf-day56-scan-feed-schema-evolution"
WS_DIR = "/Shared/cmf-day56"
TITLE = "Databricks day 56"
INT_MAX = 2**31 - 1
COLS = ("scan_id", "store", "sku", "qty", "price", "channel")

# round 1: old POS, in-store only, 32-bit scan ids, no channel column
ROUND1 = [
    (1001, "north", "milk-1gal", 2, 3.49), (1002, "north", "eggs-12", 1, 2.99),
    (1003, "north", "bananas-lb", 3, 0.59), (1004, "south", "bread-white", 1, 2.79),
    (1005, "south", "milk-1gal", 1, 3.49), (1006, "south", "coffee-12oz", 1, 8.99),
    (1007, "east", "eggs-12", 2, 2.99), (1008, "east", "apples-3lb", 1, 4.49),
]
# round 2: new POS, 64-bit scan ids, online orders carry channel = 'online'
ROUND2 = [
    (20261130000000001, "north", "milk-1gal", 1, 3.49, "store"),
    (20261130000000002, "north", "turkey-lb", 12, 1.49, "online"),
    (20261130000000003, "south", "eggs-12", 2, 2.99, "online"),
    (20261130000000004, "south", "bread-white", 2, 2.79, "store"),
    (20261130000000005, "east", "coffee-12oz", 1, 8.99, "online"),
    (20261130000000006, "east", "bananas-lb", 4, 0.59, "store"),
    (20261130000000007, "north", "apples-3lb", 2, 4.49, "online"),
    (20261130000000008, "south", "milk-1gal", 2, 3.49, "store"),
]


def expected_rows() -> list[tuple]:
    """Python reference: round-1 rows keep their values with channel NULL; round-2 rows arrive whole."""
    rows = [(*r, None) for r in ROUND1] + list(ROUND2)
    return sorted(rows, key=lambda r: r[0])


def statements(name: str, **names: str) -> list[str]:
    text = (HERE / name).read_text()
    for k, v in names.items():
        text = text.replace("{" + k + "}", v)
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    return [s.strip() for s in body.split(";") if s.strip()]


def pipeline_sql(source: str = "scan_feed") -> str:
    return (HERE / "pipeline.sql").read_text().replace("{source}", source)


# ---------- local reference: the same ALTERs on DuckDB
def _norm(r) -> tuple:
    return (int(r[0]), str(r[1]), str(r[2]), int(r[3]), round(float(r[4]), 2), None if r[5] is None else str(r[5]))


def run_local() -> dict:
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE scans (scan_id INTEGER, store VARCHAR, sku VARCHAR, qty INTEGER, price DECIMAL(6,2))")
    con.executemany("INSERT INTO scans VALUES (?, ?, ?, ?, ?)", ROUND1)
    # without the ALTER: the new POS ids do not fit the old INT column
    overflow = 0
    for r in ROUND2:
        try:
            con.execute("INSERT INTO scans VALUES (?, ?, ?, ?, ?)", list(r[:5]))
        except duckdb.Error:
            overflow += 1
    for stmt in statements("evolve.sql", source="scans", target="scans")[:2]:   # same statements, one table here
        con.execute(stmt.replace(" COMMENT 'store or online'", ""))
    con.executemany("INSERT INTO scans VALUES (?, ?, ?, ?, ?, ?)", ROUND2)
    rows = [_norm(r) for r in con.execute(f"SELECT {', '.join(COLS)} FROM scans ORDER BY scan_id").fetchall()]
    types = {c: t.upper() for c, t, *_ in con.execute("DESCRIBE scans").fetchall()}
    by_channel = {c: (n, round(float(rev), 2)) for c, n, rev in con.execute(
        "SELECT coalesce(channel, 'before channel existed'), count(*), sum(qty * price) FROM scans "
        "GROUP BY 1 ORDER BY 1").fetchall()}
    if rows != expected_rows():
        raise SystemExit("DuckDB reference and the Python reference disagree")
    return {"rows": rows, "types": types, "overflow_without_alter": overflow, "by_channel": by_channel}


# ---------- Databricks: REST API (workspace files, pipelines) + Statement Execution API
def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<user>", text)
    return re.sub(r"\b(?!20261130)\d{7,}\b", "<id>", text)


class Refused(Exception):
    pass


def _api(method: str, path: str, body: dict | None = None, ok404: bool = False) -> dict:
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
        if ok404 and e.code in (400, 404):
            return {}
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
        raise Refused(f"{res['status']['state']}: {msg[:450]}".replace("\n", " "))
    return res.get("result", {}).get("data_array", []) or []


def compute_refused(text: str) -> bool:
    t = text.lower()
    return ("feature_disabled" in t or "not active" in t or "cancelled" in t
            or "could not be processed by the warehouse" in t)


def feature_unavailable(text: str) -> bool:
    """The Beta is gated per workspace; when it is off, ALTER TABLE on a streaming table fails with INVALID_ALTER."""
    t = text.lower()
    return "invalid_alter" in t or "streaming_table_operation_not_allowed" in t or "create or refresh command" in t


def _pipeline_errors(pid: str) -> str:
    events = _api("GET", f"/api/2.0/pipelines/{pid}/events?max_results=50", ok404=True).get("events", [])
    msgs = [e.get("message", "") for e in events if e.get("level") in ("ERROR", "WARN")]
    for e in events:
        for ex in (e.get("error") or {}).get("exceptions", [])[:1]:
            msgs.append(ex.get("message", ""))
    return " | ".join(m.replace("\n", " ")[:250] for m in msgs[:4]) or "no error events"


def run_update(pid: str, full_refresh: bool) -> None:
    uid = _api("POST", f"/api/2.0/pipelines/{pid}/updates", {"full_refresh": full_refresh})["update_id"]
    state = "QUEUED"
    for _ in range(120):                                 # up to 20 minutes (serverless start)
        time.sleep(10)
        state = _api("GET", f"/api/2.0/pipelines/{pid}/updates/{uid}").get("update", {}).get("state", state)
        if state in ("COMPLETED", "FAILED", "CANCELED"):
            break
    if state != "COMPLETED":
        raise Refused(f"update {state}: {_pipeline_errors(pid)}")


def _values(rows) -> str:
    def lit(v):
        return "NULL" if v is None else (f"{v:.2f}" if isinstance(v, float) else
                                         str(v) if isinstance(v, int) else "'" + v + "'")
    return ", ".join("(" + ", ".join(lit(v) for v in r) + ")" for r in rows)


def run_databricks() -> dict:
    warehouses = _api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
    if not warehouses:
        raise Refused("no SQL warehouse in the workspace")
    wh = next((w for w in warehouses if w.get("enable_serverless_compute")), warehouses[0])["id"]
    catalog = statement(wh, "SELECT current_catalog()")[0][0]
    target = f"{catalog}.{SCHEMA}"
    pid = None
    try:
        statement(wh, f"DROP SCHEMA IF EXISTS {target} CASCADE")
        statement(wh, f"CREATE SCHEMA {target}")
        statement(wh, f"CREATE TABLE {target}.scan_feed (scan_id INT, store STRING, sku STRING, qty INT, "
                      "price DECIMAL(6,2)) TBLPROPERTIES ('delta.enableTypeWidening' = 'true')")
        _api("POST", "/api/2.0/workspace/mkdirs", {"path": WS_DIR})
        _api("POST", "/api/2.0/workspace/import", {
            "path": f"{WS_DIR}/pipeline.sql", "format": "RAW", "overwrite": True,
            "content": base64.b64encode(pipeline_sql(f"{target}.scan_feed").encode()).decode()})
        pid = _api("POST", "/api/2.0/pipelines", {
            "name": PIPELINE_NAME, "serverless": True, "catalog": catalog, "schema": SCHEMA,
            "continuous": False, "development": True, "channel": "PREVIEW",
            "configuration": {"pipelines.externalMetadata.enabled": "true"},
            "libraries": [{"file": {"path": f"/Workspace{WS_DIR}/pipeline.sql"}}],
        })["pipeline_id"]
        statement(wh, f"INSERT INTO {target}.scan_feed VALUES {_values(ROUND1)}")
        run_update(pid, full_refresh=True)               # first build
        for stmt in statements("evolve.sql", source=f"{target}.scan_feed", target=f"{target}.scans"):
            statement(wh, stmt)
        statement(wh, f"INSERT INTO {target}.scan_feed (scan_id, store, sku, qty, price, channel) "
                      f"VALUES {_values(ROUND2)}")
        try:
            run_update(pid, full_refresh=False)
        except Refused as e:                             # a widened source may stop the stream once, then restart
            if "schema" not in str(e).lower():
                raise
            run_update(pid, full_refresh=False)
        rows = [_norm(r) for r in statement(wh, f"SELECT {', '.join(COLS)} FROM {target}.scans ORDER BY scan_id")]
        types = {r[0]: r[1].upper() for r in statement(wh, f"DESCRIBE TABLE {target}.scans")
                 if r[0] and not r[0].startswith("#")}
        return {"rows": rows, "types": types}
    finally:  # leave nothing behind
        for step in (lambda: pid and _api("DELETE", f"/api/2.0/pipelines/{pid}", ok404=True),
                     lambda: _api("POST", "/api/2.0/workspace/delete", {"path": WS_DIR, "recursive": True},
                                  ok404=True),
                     lambda: statement(wh, f"DROP SCHEMA IF EXISTS {target} CASCADE")):
            try:
                step()
            except Exception as e:  # noqa: BLE001 - cleanup problems are reported, not fatal
                print(f"::warning title={TITLE} cleanup::{_redact(str(e))[:300]}")


# ---------- comparison and summary
def compare(cloud: dict, local: dict) -> list[str]:
    errors = []
    if cloud["rows"] != local["rows"]:
        lset, cset = set(local["rows"]), set(cloud["rows"])
        errors.append(f"{len(cloud['rows'])} rows read, {len(local['rows'])} expected; missing "
                      f"{sorted(lset - cset, key=lambda r: r[0])[:2]}, extra {sorted(cset - lset, key=lambda r: r[0])[:2]}")
    if cloud["types"].get("scan_id") != "BIGINT":
        errors.append(f"scan_id is {cloud['types'].get('scan_id')}, expected BIGINT")
    if cloud["types"].get("channel") != "STRING":
        errors.append(f"channel is {cloud['types'].get('channel')}, expected STRING")
    return errors


def summarise(local: dict) -> dict:
    rows = local["rows"]
    online = [r for r in rows if r[5] == "online"]
    return {
        "round1_scans": len(ROUND1), "round2_scans": len(ROUND2), "rows_after": len(rows),
        "round1_rows_channel_null": sum(1 for r in rows if r[5] is None),
        "round2_ids_over_int_max": sum(1 for r in ROUND2 if r[0] > INT_MAX),
        "round2_inserts_failing_without_alter": local["overflow_without_alter"],
        "scan_id_type_after": "BIGINT",
        "online_orders": len(online),
        "online_revenue": round(sum(r[3] * r[4] for r in online), 2),
        "revenue_by_channel": {k: {"scans": n, "revenue": rev} for k, (n, rev) in local["by_channel"].items()},
        "full_refresh_needed": False,
        "headline": f"{len(ROUND1)} in-store scans, then ALTER TABLE adds channel and widens scan_id to BIGINT; "
                    f"{len(ROUND2)} new scans ({len(online)} online) land with no full refresh: {len(rows)} rows, "
                    f"none lost or duplicated",
    }


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--local"
    if mode == "--sql":
        print(pipeline_sql())
        print("\n".join(s + ";" for s in statements("evolve.sql", source="scan_feed", target="scans")))
    elif mode == "--databricks":
        local = run_local()
        try:
            cloud = run_databricks()
        except Refused as e:
            msg = _redact(str(e))
            if compute_refused(msg):
                print(f"::warning title={TITLE}::the workspace refused ({msg[:350]}); the account looks inactive, so "
                      "streaming-table ALTER TABLE was verified locally only (nothing was left behind)")
                raise SystemExit(0)
            if feature_unavailable(msg):
                print(f"::warning title={TITLE}::ALTER TABLE on a streaming table is not enabled for this workspace "
                      f"({msg[:350]}); the Beta is enabled by Databricks per workspace. Verified locally only")
                raise SystemExit(0)
            print(f"::error title={TITLE} failed::{msg[:800]}")
            raise SystemExit(1)
        errors = compare(cloud, local)
        if errors:
            print(f"::error title=Databricks result differs from local::{json.dumps(errors)[:850]}")
            raise SystemExit(1)
        s = summarise(local)
        print(f"::notice title={TITLE}::streaming table evolved with ALTER TABLE (ADD COLUMN, ALTER COLUMN TYPE "
              f"BIGINT) and matched local on every row with no full refresh: {s['headline']}")
    else:
        summary = summarise(run_local())
        (HERE / "result.json").write_text(json.dumps({"engine": "DuckDB with the same ALTER statements (local) / "
                                                      "Lakeflow serverless pipeline streaming table (cloud)",
                                                      **summary}, indent=2) + "\n")
        print(json.dumps(summary, indent=2))
