"""Day 54 (Databricks): a grocery catalog kept current from a sparse supplier feed with **AUTO CDC partial updates**
(`COLUMNS TO UPDATE <status_column>`, Lakeflow Spark Declarative Pipelines).

The supplier sends change events that carry only the columns that changed; the rest arrive NULL. Each event also
lists the columns it means to write in `updated_columns` (ARRAY<STRING>). Two of those writes are deliberate NULLs:
the turkey promo ends (promo_price -> NULL) and the stuffing is reformulated gluten-free (allergen_note -> NULL).
Round 1 lands events 1-6 (four new SKUs, a promo, a price change); round 2 lands events 7-12 (the turkey moves to the
frozen aisle, the promo ends, a rename, the reformulation, the pie is discontinued, dinner rolls are added).

  python partial.py --local       # Python + DuckDB references and the two wrong alternatives; writes result.json
  python partial.py --sql         # print pipeline.sql with the source filled in
  python partial.py --databricks  # GitHub Actions: append each round, run a pipeline update, compare to local

What must match: after each round, every catalog cell (SKU x column) read from the target equals the Python
reference, which equals a DuckDB query straight from the feed (per column: the latest event that lists it). Shown
for contrast, computed locally: a plain full-row upsert (NULLs wipe values the event never meant to touch) and
IGNORE NULL UPDATES (the ended promo and the old allergen note can never be cleared).

Cloud: a scratch schema gets the catalog_feed Delta table; a serverless pipeline (PREVIEW channel, development mode)
holds the flow. A refused workspace (inactive Free Edition, compute disabled) or COLUMNS TO UPDATE not being available
is a warning: the feature was then verified locally only. Pipeline, workspace folder and schema are deleted on exit.
Results go out as ::notice / ::warning / ::error annotations, redacted.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "cmf_day54_scratch"
PIPELINE_NAME = "cmf-day54-catalog-partial-updates"
WS_DIR = "/Shared/cmf-day54"
TITLE = "Databricks day 54"
COLS = ("name", "price", "promo_price", "aisle", "allergen_note")
ALL = list(COLS)

# (seq, sku, operation, updated_columns, {column: value}); a column not in the dict arrives NULL
FEED = [
    (1, "turkey", "UPSERT", ALL, {"name": "Whole turkey", "price": 1.49, "aisle": "meat"}),
    (2, "stuffing", "UPSERT", ALL, {"name": "Stuffing mix", "price": 3.49, "aisle": "pantry",
                                    "allergen_note": "contains wheat"}),
    (3, "cranberry", "UPSERT", ALL, {"name": "Cranberry sauce", "price": 2.99, "aisle": "pantry"}),
    (4, "pie", "UPSERT", ALL, {"name": "Pumpkin pie", "price": 7.99, "aisle": "bakery",
                               "allergen_note": "contains wheat, milk, eggs"}),
    (5, "turkey", "UPSERT", ["promo_price"], {"promo_price": 0.99}),               # promo starts
    (6, "stuffing", "UPSERT", ["price"], {"price": 3.29}),                         # price change only
    (7, "turkey", "UPSERT", ["aisle"], {"aisle": "frozen"}),                       # moved to the frozen aisle
    (8, "turkey", "UPSERT", ["promo_price"], {}),                                  # promo ends: explicit NULL
    (9, "cranberry", "UPSERT", ["name"], {"name": "Whole-berry cranberry sauce"}),  # rename only
    (10, "stuffing", "UPSERT", ["name", "allergen_note"], {"name": "Gluten-free stuffing mix"}),  # note cleared
    (11, "pie", "DELETE", [], {}),                                                 # discontinued
    (12, "rolls", "UPSERT", ALL, {"name": "Dinner rolls", "price": 3.99, "promo_price": 2.99, "aisle": "bakery",
                                  "allergen_note": "contains wheat"}),
]
ROUNDS = [[1, 2, 3, 4, 5, 6], [7, 8, 9, 10, 11, 12]]   # events landed before each pipeline update


def landed(upto: int) -> list[tuple]:
    seqs = {s for rnd in ROUNDS[:upto + 1] for s in rnd}
    return [e for e in FEED if e[0] in seqs]


# ---------- local references
def apply(events, how: str = "partial") -> dict[str, dict]:
    """how: 'partial' (COLUMNS TO UPDATE), 'full' (plain upsert: every column from the event, NULLs included) or
    'ignore_nulls' (IGNORE NULL UPDATES: a NULL never overwrites)."""
    table: dict[str, dict] = {}
    for seq, sku, op, cols, vals in sorted(events, key=lambda e: e[0]):
        if op == "DELETE":
            table.pop(sku, None)
            continue
        row = table.setdefault(sku, {c: None for c in COLS})
        for c in COLS:
            v = vals.get(c)
            if how == "full" or (how == "partial" and c in cols) or (how == "ignore_nulls" and v is not None):
                row[c] = v
    return {k: table[k] for k in sorted(table)}


def cells(table: dict[str, dict]) -> dict[str, object]:
    return {f"{sku}.{c}": row[c] for sku, row in table.items() for c in COLS}


FROM_FEED_SQL = """
-- straight from the raw feed: a SKU exists if its latest event is not a DELETE; each column takes the value of the
-- latest event (by seq) that lists it in updated_columns
WITH last AS (SELECT sku, arg_max(operation, seq) AS op FROM catalog_feed GROUP BY sku)
SELECT l.sku, {cols}
FROM last l WHERE l.op <> 'DELETE' ORDER BY l.sku"""


def duckdb_table(upto: int) -> dict[str, dict]:
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE catalog_feed (seq INT, sku VARCHAR, operation VARCHAR, updated_columns VARCHAR[], "
                "name VARCHAR, price DECIMAL(6,2), promo_price DECIMAL(6,2), aisle VARCHAR, allergen_note VARCHAR)")
    con.executemany("INSERT INTO catalog_feed VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [(s, k, op, cols, *[v.get(c) for c in COLS]) for s, k, op, cols, v in landed(upto)])
    sub = ", ".join(f"(SELECT f.{c} FROM catalog_feed f WHERE f.sku = l.sku AND list_contains(f.updated_columns, "
                    f"'{c}') ORDER BY f.seq DESC LIMIT 1) AS {c}" for c in COLS)
    out = {}
    for r in con.execute(FROM_FEED_SQL.format(cols=sub)).fetchall():
        out[r[0]] = {c: _val(c, v) for c, v in zip(COLS, r[1:])}
    return out


def _val(col: str, v):
    if v is None:
        return None
    return round(float(v), 2) if col in ("price", "promo_price") else str(v)


def run_local() -> list[dict]:
    tables = []
    for i in range(len(ROUNDS)):
        py = apply(landed(i))
        if py != duckdb_table(i):
            raise SystemExit(f"round {i + 1}: Python and DuckDB references disagree")
        tables.append(py)
    return tables


def pipeline_sql(source: str = "catalog_feed") -> str:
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


def feature_unavailable(text: str) -> bool:
    t = text.lower()
    return "columns to update" in t or "columns_to_update" in t or "status column" in t or "preview" in t


def _pipeline_errors(pid: str) -> str:
    events = _api("GET", f"/api/2.0/pipelines/{pid}/events?max_results=50", ok404=True).get("events", [])
    msgs = [e.get("message", "") for e in events if e.get("level") in ("ERROR", "WARN")]
    for e in events:
        for ex in (e.get("error") or {}).get("exceptions", [])[:1]:
            msgs.append(ex.get("message", ""))
    return " | ".join(m.replace("\n", " ")[:250] for m in msgs[:4]) or "no error events"


def run_update(pid: str, rnd: int) -> None:
    uid = _api("POST", f"/api/2.0/pipelines/{pid}/updates", {"full_refresh": rnd == 0})["update_id"]
    state = "QUEUED"
    for _ in range(120):                                 # up to 20 minutes (serverless start)
        time.sleep(10)
        state = _api("GET", f"/api/2.0/pipelines/{pid}/updates/{uid}").get("update", {}).get("state", state)
        if state in ("COMPLETED", "FAILED", "CANCELED"):
            break
    if state != "COMPLETED":
        raise Refused(f"round {rnd + 1} update {state}: {_pipeline_errors(pid)}")


def _sql_lit(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, float):
        return f"{v:.2f}"
    return "'" + str(v).replace("'", "''") + "'"


def _values(events) -> str:
    out = []
    for s, k, op, cols, v in events:
        arr = "CAST(array() AS ARRAY<STRING>)" if not cols else "array(" + ", ".join(_sql_lit(c) for c in cols) + ")"
        out.append(f"({s}, '{k}', '{op}', {arr}, " + ", ".join(_sql_lit(v.get(c)) for c in COLS) + ")")
    return ", ".join(out)


def run_databricks() -> list[dict]:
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
        statement(wh, f"CREATE TABLE {target}.catalog_feed (seq INT, sku STRING, operation STRING, "
                      "updated_columns ARRAY<STRING>, name STRING, price DECIMAL(6,2), promo_price DECIMAL(6,2), "
                      "aisle STRING, allergen_note STRING)")
        _api("POST", "/api/2.0/workspace/mkdirs", {"path": WS_DIR})
        _api("POST", "/api/2.0/workspace/import", {
            "path": f"{WS_DIR}/pipeline.sql", "format": "RAW", "overwrite": True,
            "content": base64.b64encode(pipeline_sql(f"{target}.catalog_feed").encode()).decode()})
        pid = _api("POST", "/api/2.0/pipelines", {
            "name": PIPELINE_NAME, "serverless": True, "catalog": catalog, "schema": SCHEMA,
            "continuous": False, "development": True, "channel": "PREVIEW",
            "libraries": [{"file": {"path": f"/Workspace{WS_DIR}/pipeline.sql"}}],
        })["pipeline_id"]
        tables = []
        for i, rnd in enumerate(ROUNDS):
            statement(wh, f"INSERT INTO {target}.catalog_feed VALUES {_values([e for e in FEED if e[0] in rnd])}")
            run_update(pid, i)
            got = statement(wh, f"SELECT sku, {', '.join(COLS)} FROM {target}.catalog ORDER BY sku")
            tables.append({r[0]: {c: _val(c, v) for c, v in zip(COLS, r[1:])} for r in got})
        return tables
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
def compare(cloud: list[dict], local: list[dict]) -> list[str]:
    errors = []
    for i, (c, l) in enumerate(zip(cloud, local)):
        cc, lc = cells(c), cells(l)
        diff = sorted(k for k in set(cc) | set(lc) if cc.get(k, "<absent>") != lc.get(k, "<absent>"))
        if diff:
            errors.append(f"round {i + 1}: {len(diff)} of {len(lc)} cells differ, e.g. "
                          + ", ".join(f"{k}: cloud {cc.get(k, '<absent>')} local {lc.get(k, '<absent>')}"
                                      for k in diff[:3]))
    if len(cloud) != len(local):
        errors.append(f"{len(cloud)} rounds read, {len(local)} expected")
    return errors


def wrong_cells(how: str) -> list[str]:
    right, other = cells(apply(FEED)), cells(apply(FEED, how))
    return sorted(k for k in right if right[k] != other.get(k))


def summarise(tables: list[dict]) -> dict:
    final = tables[-1]
    full, ign = wrong_cells("full"), wrong_cells("ignore_nulls")
    partial_events = sum(1 for e in FEED if e[2] == "UPSERT" and len(e[3]) < len(COLS))
    explicit_nulls = sum(1 for e in FEED if e[2] == "UPSERT" for c in e[3] if e[4].get(c) is None
                         and len(e[3]) < len(COLS))
    return {
        "feed_events": len(FEED), "partial_events": partial_events, "explicit_null_writes": explicit_nulls,
        "deletes": sum(1 for e in FEED if e[2] == "DELETE"),
        "rounds": [{"round": i + 1, "events_landed": ROUNDS[i], "skus": len(t), "cells": len(t) * len(COLS)}
                   for i, t in enumerate(tables)],
        "catalog": final,
        "full_row_upsert_wrong_cells": full,
        "ignore_null_updates_wrong_cells": ign,
        "headline": f"{len(FEED)} events ({partial_events} partial, {explicit_nulls} deliberate NULLs) -> "
                    f"{len(final)} SKUs, every cell right; a full-row upsert gets {len(full)} of "
                    f"{len(final) * len(COLS)} cells wrong, IGNORE NULL UPDATES {len(ign)}",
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
                      "COLUMNS TO UPDATE was verified locally only (nothing was left behind)")
                raise SystemExit(0)
            if feature_unavailable(msg):
                print(f"::warning title={TITLE}::COLUMNS TO UPDATE is not available here ({msg[:350]}); it may "
                      "need the PREVIEW channel or enabling on the Previews page. Verified locally only")
                raise SystemExit(0)
            print(f"::error title={TITLE} failed::{msg[:800]}")
            raise SystemExit(1)
        errors = compare(cloud, local)
        if errors:
            print(f"::error title=Databricks result differs from local::{json.dumps(errors)[:850]}")
            raise SystemExit(1)
        s = summarise(local)
        print(f"::notice title={TITLE}::AUTO CDC with COLUMNS TO UPDATE on a serverless pipeline matched local on "
              f"every catalog cell after both rounds ({[len(t) for t in local]} SKUs): {s['headline']}")
    else:
        tables = run_local()
        summary = summarise(tables)
        (HERE / "result.json").write_text(json.dumps({"engine": "Python + DuckDB from-feed references (local) / "
                                                      "Lakeflow serverless pipeline with AUTO CDC COLUMNS TO UPDATE "
                                                      "(cloud)", **summary}, indent=2) + "\n")
        print(json.dumps(summary, indent=2))
