"""Day 63 (Databricks): dedupe retried POS uploads per drop and total each drop per store with
**streaming_batch_id()** (GA, Databricks platform release notes 2026-12-07: "run aggregation, deduplication, sorting,
and window functions statelessly on each micro-batch, without foreachBatch").

Two stores' registers upload scans in drops. A register that times out retries its upload, so a drop can hold the
same scan twice; once in a while a register resends an old scan in a later drop. One Lakeflow pipeline (serverless,
PREVIEW channel) holds two streaming tables (pipeline.sql):

* scans_dedup: SELECT DISTINCT streaming_batch_id() AS batch_id, ... FROM STREAM(pos_drops): the retries inside a
  drop go, with no state store and no watermark; the late resend in a later drop is kept (per-batch on purpose);
* drop_store_totals: GROUP BY streaming_batch_id(), store_id: raw rows, distinct scans and value as uploaded, per drop.

  python pos_drops.py --local       # pure Python + DuckDB references per drop; writes result.json
  python pos_drops.py --sql         # print pipeline.sql with the source filled in
  python pos_drops.py --databricks  # GitHub Actions: append each drop, run one update, compare both tables to local

Cloud batch IDs start at 0 and go up by one per micro-batch; they are mapped to drops 1..3 by rank, so the check does
not depend on the exact numbers. A refused workspace (inactive Free Edition, compute disabled) or the function not
being available is a warning (verified locally only). The pipeline, the workspace folder and the scratch schema are
deleted on exit. Results go out as ::notice / ::warning / ::error annotations, redacted.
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
SCHEMA = "cmf_day63_scratch"
PIPELINE_NAME = "cmf-day63-pos-drop-dedup-batch-id"
WS_DIR = "/Shared/cmf-day63"
TITLE = "Databricks day 63"

# (store_id, register_id, scan_id, sku, qty, price_cents); a repeated tuple in a drop is a retried upload
DROPS = [
    [   # drop 1: R1 at S1 retries its upload (2 scans twice), S2 clean
        ("S1", "R1", "S1-0001", "4011", 3, 59), ("S1", "R1", "S1-0002", "0702", 1, 389),
        ("S1", "R1", "S1-0001", "4011", 3, 59), ("S1", "R1", "S1-0002", "0702", 1, 389),
        ("S1", "R2", "S1-0003", "2201", 2, 499), ("S2", "R1", "S2-0001", "0711", 1, 419),
        ("S2", "R1", "S2-0002", "0903", 4, 489), ("S2", "R2", "S2-0003", "4011", 6, 62),
    ],
    [   # drop 2: S2 R2 retries one scan; S1 R2 resends S1-0003 from drop 1 (a late resend, kept per batch)
        ("S1", "R1", "S1-0004", "0702", 2, 389), ("S1", "R2", "S1-0003", "2201", 2, 499),
        ("S1", "R2", "S1-0005", "0711", 1, 429), ("S2", "R2", "S2-0004", "2201", 1, 489),
        ("S2", "R2", "S2-0004", "2201", 1, 489), ("S2", "R1", "S2-0005", "0702", 2, 399),
    ],
    [   # drop 3: S1 only, one scan uploaded three times
        ("S1", "R1", "S1-0006", "4011", 5, 59), ("S1", "R1", "S1-0006", "4011", 5, 59),
        ("S1", "R1", "S1-0006", "4011", 5, 59), ("S1", "R2", "S1-0007", "0903", 1, 479),
    ],
]


# ---------- local references
def reference(upto: int) -> tuple[list[tuple], list[tuple]]:
    """Plain Python. Returns (dedup rows with drop number, per drop+store totals) after drops 1..upto+1."""
    dedup, totals = set(), []
    for d, rows in enumerate(DROPS[:upto + 1], start=1):
        dedup |= {(d, *r) for r in rows}
        for store in sorted({r[0] for r in rows}):
            rs = [r for r in rows if r[0] == store]
            totals.append((d, store, len(rs), len({r[2] for r in rs}), sum(r[4] * r[5] for r in rs)))
    return sorted(dedup), sorted(totals)


def duckdb_state(upto: int) -> tuple[list[tuple], list[tuple]]:
    """The same two queries in DuckDB, with the drop number standing in for streaming_batch_id()."""
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE pos_drops (drop_no INT, store_id VARCHAR, register_id VARCHAR, scan_id VARCHAR, "
                "sku VARCHAR, qty INT, price_cents INT)")
    con.executemany("INSERT INTO pos_drops VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(d, *r) for d, rows in enumerate(DROPS[:upto + 1], start=1) for r in rows])
    dedup = con.execute("SELECT DISTINCT drop_no, store_id, register_id, scan_id, sku, qty, price_cents "
                        "FROM pos_drops ORDER BY ALL").fetchall()
    totals = con.execute("SELECT drop_no, store_id, count(*), count(DISTINCT scan_id), sum(qty * price_cents)::BIGINT "
                         "FROM pos_drops GROUP BY drop_no, store_id ORDER BY ALL").fetchall()
    return [tuple(r) for r in dedup], [tuple(r) for r in totals]


def run_local() -> list[tuple[list[tuple], list[tuple]]]:
    states = []
    for i in range(len(DROPS)):
        ref = reference(i)
        if duckdb_state(i) != ref:
            raise SystemExit(f"drop {i + 1}: DuckDB and Python references disagree")
        states.append(ref)
    return states


def pipeline_sql(source: str = "pos_drops") -> str:
    return (HERE / "pipeline.sql").read_text().replace("{source}", source)


# ---------- Databricks: REST API (workspace files, pipelines) + Statement Execution API
def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<user>", text)
    return re.sub(r"\b\d{7,}\b", "<id>", text)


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


def function_unavailable(text: str) -> bool:
    t = text.lower()
    return "streaming_batch_id" in t or "unresolved_routine" in t or "preview" in t


def _pipeline_errors(pid: str) -> str:
    events = _api("GET", f"/api/2.0/pipelines/{pid}/events?max_results=50", ok404=True).get("events", [])
    msgs = [e.get("message", "") for e in events if e.get("level") in ("ERROR", "WARN")]
    for e in events:
        for ex in (e.get("error") or {}).get("exceptions", [])[:1]:
            msgs.append(ex.get("message", ""))
    return " | ".join(m.replace("\n", " ")[:250] for m in msgs[:4]) or "no error events"


def run_update(pid: str, n: int) -> None:
    uid = _api("POST", f"/api/2.0/pipelines/{pid}/updates", {"full_refresh": n == 0})["update_id"]
    state = "QUEUED"
    for _ in range(120):                                 # up to 20 minutes (serverless start)
        time.sleep(10)
        state = _api("GET", f"/api/2.0/pipelines/{pid}/updates/{uid}").get("update", {}).get("state", state)
        if state in ("COMPLETED", "FAILED", "CANCELED"):
            break
    if state != "COMPLETED":
        raise Refused(f"drop {n + 1} update {state}: {_pipeline_errors(pid)}")


def _values(rows: list[tuple]) -> str:
    return ", ".join(f"('{s}', '{r}', '{c}', '{k}', {q}, {p})" for s, r, c, k, q, p in rows)


DEDUP_INT_COLS = (5, 6)        # qty, price_cents (column 0 is the batch ID)
TOTALS_INT_COLS = (2, 3, 4)    # raw_rows, distinct_scans, raw_cents


def by_rank(rows: list[list], int_cols: tuple[int, ...]) -> list[tuple]:
    """Map cloud batch IDs (0, 1, 2 ... in order) to drop numbers 1, 2, 3 by rank; cast the numeric columns (the
    Statement Execution API returns every value as a string)."""
    rank = {b: i + 1 for i, b in enumerate(sorted({int(r[0]) for r in rows}))}
    return sorted(tuple(rank[int(v)] if i == 0 else int(v) if i in int_cols else v for i, v in enumerate(r))
                  for r in rows)


def run_databricks() -> tuple[list, list]:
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
        statement(wh, f"CREATE TABLE {target}.pos_drops (store_id STRING, register_id STRING, scan_id STRING, "
                      "sku STRING, qty INT, price_cents INT)")
        _api("POST", "/api/2.0/workspace/mkdirs", {"path": WS_DIR})
        _api("POST", "/api/2.0/workspace/import", {
            "path": f"{WS_DIR}/pipeline.sql", "format": "RAW", "overwrite": True,
            "content": base64.b64encode(pipeline_sql(f"{target}.pos_drops").encode()).decode()})
        pid = _api("POST", "/api/2.0/pipelines", {
            "name": PIPELINE_NAME, "serverless": True, "catalog": catalog, "schema": SCHEMA,
            "continuous": False, "development": True, "channel": "PREVIEW",
            "libraries": [{"file": {"path": f"/Workspace{WS_DIR}/pipeline.sql"}}],
        })["pipeline_id"]
        states = []
        for i, rows in enumerate(DROPS):
            statement(wh, f"INSERT INTO {target}.pos_drops VALUES {_values(rows)}")
            run_update(pid, i)
            dedup = statement(wh, f"SELECT batch_id, store_id, register_id, scan_id, sku, qty, price_cents "
                                  f"FROM {target}.scans_dedup")
            totals = statement(wh, f"SELECT batch_id, store_id, raw_rows, distinct_scans, raw_cents "
                                   f"FROM {target}.drop_store_totals")
            states.append((by_rank(dedup, DEDUP_INT_COLS), by_rank(totals, TOTALS_INT_COLS)))
        return states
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
def compare(cloud: list, local: list) -> list[str]:
    errors = []
    for i, ((cd, ct), (ld, lt)) in enumerate(zip(cloud, local)):
        for name, c, l in (("scans_dedup", cd, ld), ("drop_store_totals", ct, lt)):
            c = sorted(map(tuple, c))
            if c != l:
                errors.append(f"drop {i + 1} {name}: {len(c)} rows vs {len(l)}; only cloud "
                              f"{sorted(set(c) - set(l))[:2]}, only local {sorted(set(l) - set(c))[:2]}")
    if len(cloud) != len(local):
        errors.append(f"{len(cloud)} drops read, {len(local)} expected")
    return errors


def summarise(states: list) -> dict:
    dedup, totals = states[-1]
    raw = sum(len(d) for d in DROPS)
    per_drop = []
    for d in range(1, len(DROPS) + 1):
        t = [r for r in totals if r[0] == d]
        per_drop.append({"drop": d, "raw_rows": sum(r[2] for r in t), "kept_rows": sum(1 for r in dedup if r[0] == d),
                         "retries_removed": sum(r[2] - r[3] for r in t),
                         "stores": {r[1]: {"raw_rows": r[2], "scans": r[3]} for r in t}})
    scan_ids = [r[3] for r in dedup]
    late = sorted({s for s in scan_ids if scan_ids.count(s) > 1})
    clean_cents = sum(r[5] * r[6] for r in dedup)
    raw_cents = sum(r[4] for r in totals)
    return {
        "drops": len(DROPS), "stores": 2, "raw_rows": raw, "rows_after_per_drop_dedup": len(dedup),
        "retries_removed_within_drops": raw - len(dedup), "late_resends_kept": late,
        "unique_scans_overall": len(set(scan_ids)),
        "raw_value_cents": raw_cents, "deduped_value_cents": clean_cents, "per_drop": per_drop,
        "headline": f"{raw} uploaded scan rows in {len(DROPS)} drops -> {len(dedup)} after per-drop dedup with "
                    f"streaming_batch_id() ({raw - len(dedup)} retries removed, no state store); "
                    f"{len(late)} late resend across drops kept on purpose",
    }


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--local"
    if mode == "--sql":
        print(pipeline_sql())
    elif mode == "--databricks":
        local = run_local()
        try:
            cloud = run_databricks()
        except Refused as e:
            msg = _redact(str(e))
            if compute_refused(msg):
                print(f"::warning title={TITLE}::the workspace refused ({msg[:350]}); the account looks inactive, so "
                      "streaming_batch_id() was verified locally only (nothing was left behind)")
                raise SystemExit(0)
            if function_unavailable(msg):
                print(f"::warning title={TITLE}::streaming_batch_id() is not available here ({msg[:350]}); "
                      "verified locally only")
                raise SystemExit(0)
            print(f"::error title={TITLE} failed::{msg[:800]}")
            raise SystemExit(1)
        errors = compare(cloud, local)
        if errors:
            print(f"::error title=Databricks result differs from local::{json.dumps(errors)[:850]}")
            raise SystemExit(1)
        s = summarise(cloud)
        print(f"::notice title={TITLE}::streaming_batch_id() on a serverless pipeline matched local after all 3 "
              f"drops: {s['headline']}")
    else:
        states = run_local()
        summary = summarise(states)
        (HERE / "result.json").write_text(json.dumps({"engine": "pure Python + DuckDB reference (local) / Lakeflow "
                                                      "serverless pipeline, streaming tables with "
                                                      "streaming_batch_id() (cloud)", **summary}, indent=2) + "\n")
        print(json.dumps(summary, indent=2))
