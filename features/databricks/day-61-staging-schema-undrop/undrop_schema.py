"""Day 61 (Databricks): get a dropped grocery staging schema back with **`UNDROP SCHEMA`** (GA in the Databricks
platform release notes, 2026-12-03), then its tables with `UNDROP TABLE`.

  python undrop_schema.py              # local reference: row counts and checksums per table, writes result.json
  python undrop_schema.py --sql        # print the setup SQL
  python undrop_schema.py --databricks # serverless SQL warehouse via the Statement Execution API (cloud.sh)

The story: `workspace.cmf_day61_staging` holds two managed tables the nightly price load reads (`shelf_prices`,
`promo_calendar`) and a comment. Someone runs `DROP SCHEMA ... CASCADE`. The documented recovery is two-phase:

  1. `SHOW SCHEMAS DROPPED IN workspace` -> pick the row whose `schema_id` was recorded when the schema was created
     (every daily run leaves a dropped copy with the same name for 7 days, so the name is ambiguous) ->
     `UNDROP SCHEMA WITH ID '<id>'`. Only the schema comes back (owner, comment, properties, grants, tags):
     "tables, volumes, and other objects that were dropped with the schema stay dropped".
  2. `SHOW TABLES DROPPED IN workspace.cmf_day61_staging` -> pick rows by the recorded table IDs ->
     `UNDROP TABLE WITH ID '<id>'` for each.

The cloud run snapshots both tables (rows, price / discount checksums) before the drop and after the recovery, and
requires both snapshots to equal the local reference, the schema to keep its ID and comment, the tables their IDs, and
the schema to come back empty before phase 2 (the documented behaviour). The schema is dropped again on exit.
"""
from __future__ import annotations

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
CATALOG, SCHEMA = "workspace", "cmf_day61_staging"
FULL = f"{CATALOG}.{SCHEMA}"
COMMENT = "Grocery staging for the nightly price load (cloud-microfeatures day 61)"
TITLE = "Databricks day 61"
TYPES = {"store_id": "STRING", "sku": "STRING", "description": "STRING", "price_cents": "INT",
         "effective_on": "DATE", "promo_id": "STRING", "discount_cents": "INT", "starts_on": "DATE",
         "ends_on": "DATE"}
CHECK_COL = {"shelf_prices": "price_cents", "promo_calendar": "discount_cents"}


def load() -> dict:
    return json.loads((HERE / "data/staging.json").read_text())


# ---- local reference ------------------------------------------------------------------------------------------

def snapshot_local(data: dict | None = None) -> dict:
    data = data or load()
    out = {}
    for t, spec in data.items():
        i = spec["columns"].index(CHECK_COL[t])
        out[t] = {"rows": len(spec["rows"]), "checksum": sum(r[i] for r in spec["rows"]),
                  "skus": len({r[spec["columns"].index("sku")] for r in spec["rows"]})}
    return out


# ---- SQL ------------------------------------------------------------------------------------------------------

def _lit(v) -> str:
    if isinstance(v, int):
        return str(v)
    if re.fullmatch(r"\d{4}-\d\d-\d\d", str(v)):
        return f"DATE'{v}'"
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def setup_sql(data: dict | None = None) -> list[str]:
    data = data or load()
    out = [f"DROP SCHEMA IF EXISTS {FULL} CASCADE",
           f"CREATE SCHEMA {FULL} COMMENT {_lit(COMMENT)}"]
    for t, spec in data.items():
        cols = ", ".join(f"{c} {TYPES[c]}" for c in spec["columns"])
        vals = ",\n  ".join("(" + ", ".join(_lit(v) for v in r) + ")" for r in spec["rows"])
        out.append(f"CREATE TABLE {FULL}.{t} ({cols})")
        out.append(f"INSERT INTO {FULL}.{t} VALUES\n  {vals}")
    return out


def snapshot_sql(data: dict | None = None) -> str:
    data = data or load()
    return "\nUNION ALL\n".join(
        f"SELECT '{t}' AS tbl, count(*) AS n, CAST(coalesce(sum({CHECK_COL[t]}), 0) AS BIGINT) AS checksum, "
        f"count(DISTINCT sku) AS skus FROM {FULL}.{t}" for t in data)


def parse_snapshot(rows: list[dict]) -> dict:
    return {r["tbl"]: {"rows": int(r["n"]), "checksum": int(r["checksum"]), "skus": int(r["skus"])} for r in rows}


# ---- the recovery planner (pure; tested locally) --------------------------------------------------------------

class RecoveryError(Exception):
    pass


def norm(row: dict) -> dict:
    """SHOW ... DROPPED columns come back as schema_id / tableid / tableId depending on the command; normalise."""
    return {re.sub(r"[^a-z]", "", str(k).lower()): v for k, v in row.items()}


def pick_schema(dropped: list[dict], live: list[str], schema: str, schema_id: str) -> str:
    """The UNDROP SCHEMA statement for the schema recorded at creation. Refuses when a live schema has the name
    (UC_UNDROP_RESOURCE_NAME_ALREADY_EXISTS) or the recorded ID is not recoverable; ignores earlier drops of the
    same name, which a by-name UNDROP could pick instead."""
    if schema in live:
        raise RecoveryError(f"a live schema named {schema} exists; rename it before UNDROP")
    rows = [norm(r) for r in dropped]
    same = [r for r in rows if r.get("schemaname") == schema]
    if not any(r.get("schemaid") == schema_id for r in same):
        raise RecoveryError(f"schema {schema} with the recorded ID is not in SHOW SCHEMAS DROPPED "
                            f"({len(same)} dropped schema(s) with that name)")
    return f"UNDROP SCHEMA WITH ID '{schema_id}'"


def pick_tables(dropped: list[dict], table_ids: dict[str, str]) -> list[str]:
    """UNDROP TABLE statements for exactly the recorded tables (by ID), in name order."""
    rows = [norm(r) for r in dropped]
    have = {r.get("tableid") for r in rows}
    missing = sorted(t for t, i in table_ids.items() if i not in have)
    if missing:
        raise RecoveryError(f"not in SHOW TABLES DROPPED: {missing}")
    return [f"UNDROP TABLE WITH ID '{table_ids[t]}'" for t in sorted(table_ids)]


def summarise(snap: dict, same_name_dropped: int | None = None) -> dict:
    out = {"schema": FULL, "tables": len(snap), "rows": sum(s["rows"] for s in snap.values()),
           "per_table": snap, "tables_after_schema_undrop": 0, "statements": [
               "DROP SCHEMA ... CASCADE", "SHOW SCHEMAS DROPPED IN workspace", "UNDROP SCHEMA WITH ID",
               "SHOW TABLES DROPPED IN workspace.cmf_day61_staging", "UNDROP TABLE WITH ID (x2)"]}
    if same_name_dropped is not None:
        out["same_name_dropped"] = same_name_dropped
    return out


# ---- cloud (Statement Execution API + Unity Catalog REST) -----------------------------------------------------

class Refused(Exception):
    pass


def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<user>", text)
    text = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<uuid>", text)
    return re.sub(r"\b\d{7,}\b", "<id>", text)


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


class Warehouse:
    def __init__(self, wh: str):
        self.wh = wh

    def run(self, text: str) -> list[dict]:
        res = _api("POST", "/api/2.0/sql/statements",
                   {"warehouse_id": self.wh, "statement": text, "wait_timeout": "50s",
                    "on_wait_timeout": "CONTINUE"})
        for _ in range(60):
            if res["status"]["state"] not in ("PENDING", "RUNNING"):
                break
            time.sleep(5)
            res = _api("GET", f"/api/2.0/sql/statements/{res['statement_id']}")
        if res["status"]["state"] != "SUCCEEDED":
            msg = res["status"].get("error", {}).get("message", "")
            raise RuntimeError(f"{res['status']['state']}: {msg[:450]}".replace("\n", " "))
        cols = [c["name"] for c in res.get("manifest", {}).get("schema", {}).get("columns", [])]
        return [dict(zip(cols, r)) for r in res.get("result", {}).get("data_array", []) or []]


def uc(kind: str, full: str) -> dict:
    return _api("GET", f"/api/2.1/unity-catalog/{kind}/{urllib.parse.quote(full)}")


def compute_refused(text: str) -> bool:
    t = text.lower()
    return ("feature_disabled" in t or "not active" in t or "cancelled" in t
            or "could not be processed by the warehouse" in t)


def not_available(text: str) -> bool:
    t = text.lower()
    return ("undrop" in t or "dropped" in t) and ("parse_syntax_error" in t or "not supported" in t
                                                  or "syntax error" in t)


def with_retry(w: Warehouse, text: str, tries: int = 12) -> list[dict]:
    """UNDROP right after a DROP can fail with UC_UNDROP_RESOURCE_NOT_READY; wait and retry."""
    for i in range(tries):
        try:
            return w.run(text)
        except RuntimeError as e:
            if "NOT_READY" not in str(e).upper() or i == tries - 1:
                raise
            time.sleep(10)
    return []


def run_databricks() -> int:
    data = load()
    local = snapshot_local(data)
    w = None
    try:
        whs = _api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={TITLE}::no SQL warehouse in the workspace")
            return 1
        w = Warehouse(next((x for x in whs if x.get("enable_serverless_compute")), whs[0])["id"])
        for s in setup_sql(data):
            w.run(s)
        schema_id = uc("schemas", FULL)["schema_id"]
        table_ids = {t: uc("tables", f"{FULL}.{t}")["table_id"] for t in data}
        before = parse_snapshot(w.run(snapshot_sql(data)))

        w.run(f"DROP SCHEMA {FULL} CASCADE")                                   # the accident
        live = [r.get("databaseName") or r.get("namespace") or next(iter(r.values()))
                for r in w.run(f"SHOW SCHEMAS IN {CATALOG}")]
        dropped = w.run(f"SHOW SCHEMAS DROPPED IN {CATALOG}")
        same_name = sum(1 for r in map(norm, dropped) if r.get("schemaname") == SCHEMA)
        with_retry(w, pick_schema(dropped, live, SCHEMA, schema_id))           # phase 1
        tables_after_schema = len(w.run(f"SHOW TABLES IN {FULL}"))
        for s in pick_tables(w.run(f"SHOW TABLES DROPPED IN {FULL}"), table_ids):  # phase 2
            with_retry(w, s)
        after = parse_snapshot(w.run(snapshot_sql(data)))
        sch = uc("schemas", FULL)
        ids_after = {t: uc("tables", f"{FULL}.{t}")["table_id"] for t in data}
    except (Refused, RuntimeError, RecoveryError, KeyError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={TITLE}::the workspace refused ({msg[:300]}); the recovery plan was checked "
                  "against the local reference only")
            return 0
        if not_available(msg):
            print(f"::warning title={TITLE}::UNDROP SCHEMA / SHOW SCHEMAS DROPPED is not available on this "
                  f"warehouse yet ({msg[:300]}); checked locally only")
            return 0
        print(f"::error title={TITLE} failed::{msg[:700]}")
        return 1
    finally:
        if w is not None:
            try:
                w.run(f"DROP SCHEMA IF EXISTS {FULL} CASCADE")
            except (Refused, RuntimeError):
                pass
    errors = []
    if before != local:
        errors.append(f"before drop {before} != local {local}")
    if after != local:
        errors.append(f"after recovery {after} != local {local}")
    if sch.get("schema_id") != schema_id:
        errors.append("schema came back with a different ID")
    if sch.get("comment") != COMMENT:
        errors.append(f"schema comment {sch.get('comment')!r} != {COMMENT!r}")
    if ids_after != table_ids:
        errors.append("a table came back with a different ID")
    if tables_after_schema != 0:
        errors.append(f"{tables_after_schema} tables were back before UNDROP TABLE (docs: they stay dropped)")
    if errors:
        print(f"::error title={TITLE} differs from local::{_redact('; '.join(errors))[:900]}")
        return 1
    s = summarise(local, same_name)
    print(f"::notice title={TITLE}::staging schema dropped with CASCADE and recovered by ID with UNDROP SCHEMA "
          f"(picked from {same_name} dropped schema(s) with that name), comment and ID kept, 0 tables until "
          f"UNDROP TABLE; {s['tables']} tables / {s['rows']} rows back, equal to the local reference")
    return 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--local"
    if mode == "--sql":
        print(";\n".join(setup_sql()) + ";\n" + snapshot_sql() + ";")
    elif mode == "--databricks":
        raise SystemExit(run_databricks())
    else:
        snap = snapshot_local()
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "Python reference (local) / Databricks SQL + Unity Catalog REST (cloud)", **summarise(snap)},
            indent=2) + "\n")
        print(json.dumps(summarise(snap), indent=1))
