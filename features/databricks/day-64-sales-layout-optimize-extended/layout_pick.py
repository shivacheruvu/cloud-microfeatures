"""Day 64 (Databricks): let **`OPTIMIZE ... EXTENDED`** (Beta, Databricks platform release notes 2026-12-07, "Choose
clustering keys on demand with OPTIMIZE EXTENDED") pick the clustering key for a grocery sales table from the queries
analysts actually ran, and check its pick against a local file-pruning model of the same workload.

  python layout_pick.py              # local: model the workload, pick the key, write result.json
  python layout_pick.py --databricks # serverless SQL warehouse via the Statement Execution API (cloud.sh)

The story: `pos_sales` holds one row per store x day x department (3 stores x 30 days x 8 departments = 720 rows).
Analysts query it mostly by department ("how is dairy doing"), sometimes by a date range and once by store. Which
column should the table be clustered on? Locally, every candidate layout is modelled as 8 equal files sorted by the
candidate key, each with min/max stats; a query reads a file only if its predicate overlaps the file's range. The key
with the best average pruning over the workload wins (ties go to fewer columns).

The cloud run, in a scratch schema `workspace.cmf_day64_layout`:
  1. creates `pos_sales` from the same formula (`range(720)`) and turns on predictive optimization;
  2. runs the 12 workload queries (each tagged so the result cache can't serve it) and requires every answer to equal
     the local one;
  3. `ALTER TABLE ... CLUSTER BY AUTO`, then `OPTIMIZE pos_sales EXTENDED`;
  4. checks the documented output (`operation_type`, `operation_id`, `status`, `detail`) and reports the key selection:
     the chosen / recommended columns versus the local pick, or the skip reason (small tables can be ineligible);
  5. drops the schema.
A refused workspace or the Beta switched off on the Previews page is a warning; the local model still stands.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Databricks day 64"
CATALOG, SCHEMA = "workspace", "cmf_day64_layout"
TABLE = f"{CATALOG}.{SCHEMA}.pos_sales"
STORES = ["chi01", "chi02", "chi03"]
DEPTS = ["bakery", "beverages", "dairy", "frozen", "household", "meat", "pantry", "produce"]      # sorted
PRICE = [3.10, 2.40, 3.75, 4.20, 5.60, 7.90, 2.95, 1.85]
DAYS, START = 30, date(2026, 11, 1)
N = len(STORES) * DAYS * len(DEPTS)
FILES = 8
CANDIDATES = [("dept",), ("sale_date",), ("store_id",), ("dept", "sale_date"), ("sale_date", "dept")]


# ---- the table and the workload (local, deterministic) ---------------------------------------------------------

def row(i: int) -> dict:
    s, d, k = i // (DAYS * len(DEPTS)), (i // len(DEPTS)) % DAYS, i % len(DEPTS)
    units = (s * 7 + d * 3 + k * 5) % 17 + 1
    return {"store_id": STORES[s], "sale_date": (START + timedelta(days=d)).isoformat(), "dept": DEPTS[k],
            "units": units, "sales": round(units * PRICE[k], 2)}


def rows() -> list[dict]:
    return [row(i) for i in range(N)]


def _d(n: int) -> str:
    return (START + timedelta(days=n)).isoformat()


# (name, column, low, high): column BETWEEN low AND high; equality when low == high
WORKLOAD = ([(f"q{i + 1:02d}_dept_{x}", "dept", x, x)
             for i, x in enumerate(["dairy", "produce", "dairy", "meat", "bakery", "dairy", "frozen", "produce"])]
            + [("q09_week_1", "sale_date", _d(0), _d(6)), ("q10_week_3", "sale_date", _d(14), _d(20)),
               ("q11_last_5_days", "sale_date", _d(25), _d(29)),
               ("q12_store_chi02", "store_id", "chi02", "chi02")])


def answer(rs: list[dict], q: tuple) -> tuple[int, float]:
    _, col, lo, hi = q
    hit = [r for r in rs if lo <= r[col] <= hi]
    return len(hit), round(sum(r["sales"] for r in hit), 2)


def files_read(rs: list[dict], key: tuple, q: tuple) -> int:
    """Sort by the key, cut into FILES equal files with min/max per column, count files the predicate can't skip."""
    srt = sorted(rs, key=lambda r: tuple(r[c] for c in key))
    size = len(srt) // FILES
    _, col, lo, hi = q
    n = 0
    for f in range(FILES):
        chunk = srt[f * size:(f + 1) * size]
        mn, mx = min(r[col] for r in chunk), max(r[col] for r in chunk)
        n += not (mx < lo or mn > hi)
    return n


def pruning(rs: list[dict], key: tuple) -> float:
    return round(sum(1 - files_read(rs, key, q) / FILES for q in WORKLOAD) / len(WORKLOAD), 4)


def pick(rs: list[dict] | None = None) -> dict:
    rs = rs or rows()
    scores = {",".join(k): pruning(rs, k) for k in CANDIDATES}
    best = max(CANDIDATES, key=lambda k: (scores[",".join(k)], -len(k)))
    return {"scores": scores, "best": list(best)}


def summarise() -> dict:
    rs = rows()
    p = pick(rs)
    by_col = {}
    for q in WORKLOAD:
        by_col[q[1]] = by_col.get(q[1], 0) + 1
    return {
        "rows": N, "stores": len(STORES), "days": DAYS, "departments": len(DEPTS), "model_files": FILES,
        "workload_queries": len(WORKLOAD), "workload_by_column": by_col,
        "pruning_rate_by_key": p["scores"], "local_pick": p["best"],
        "answers": {q[0]: list(answer(rs, q)) for q in WORKLOAD},
    }


# ---- SQL ------------------------------------------------------------------------------------------------------

def _lit(v) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def create_sql(dialect: str = "databricks") -> str:
    """CREATE the 720-row table from range(); the same formula as row()."""
    nd = len(DEPTS)
    i = "id" if dialect == "databricks" else "range"
    arr = lambda xs: ("array(" if dialect == "databricks" else "[") + ", ".join(xs) + (")" if dialect == "databricks" else "]")
    stores, depts = arr([_lit(s) for s in STORES]), arr([_lit(d) for d in DEPTS])
    prices = arr([f"CAST({p:.2f} AS DECIMAL(6,2))" for p in PRICE])
    s, d, k = f"CAST(floor({i} / {DAYS * nd}) AS INT)", f"CAST(floor({i} / {nd}) AS INT) % {DAYS}", f"CAST({i} % {nd} AS INT)"
    units = f"(({s}) * 7 + ({d}) * 3 + ({k}) * 5) % 17 + 1"
    if dialect == "databricks":
        at = lambda a, x: f"element_at({a}, ({x}) + 1)"
        day = f"date_add(DATE'{START}', {d})"
        create = f"CREATE OR REPLACE TABLE {TABLE} AS"
    else:
        at = lambda a, x: f"{a}[({x}) + 1]"
        day = f"CAST(DATE '{START}' + CAST({d} AS INTEGER) AS DATE)"
        create = "CREATE OR REPLACE TABLE pos_sales AS"
    return (f"{create} SELECT {at(stores, s)} AS store_id, {day} AS sale_date, {at(depts, k)} AS dept, "
            f"CAST({units} AS INT) AS units, CAST(({units}) * {at(prices, k)} AS DECIMAL(10,2)) AS sales "
            f"FROM range({N})")


def query_sql(q: tuple, table: str = TABLE, tag: str = "") -> str:
    name, col, lo, hi = q
    lit = (lambda v: f"DATE'{v}'") if col == "sale_date" else _lit
    pred = f"{col} = {lit(lo)}" if lo == hi else f"{col} BETWEEN {lit(lo)} AND {lit(hi)}"
    return (f"SELECT /* cmf day64 {name} {tag} */ count(*) AS n, CAST(coalesce(sum(sales), 0) AS DOUBLE) AS sales "
            f"FROM {table} WHERE {pred}")


# ---- OPTIMIZE EXTENDED output ---------------------------------------------------------------------------------

def parse_extended(rows_: list[list], cols: list[str]) -> dict:
    """Pull the key-selection outcome out of the OPTIMIZE EXTENDED result rows."""
    want = ["operation_type", "operation_id", "status", "detail"]
    missing = [c for c in want if c not in cols]
    if missing:
        return {"error": f"output columns {cols} miss {missing}"}
    ops = [dict(zip(cols, r)) for r in rows_]
    out = {"operations": [(o["operation_type"], o["status"]) for o in ops], "selection": None}
    for o in ops:
        if o["operation_type"] not in ("AUTO_CLUSTERING_COLUMN_SELECTION", "AUTO_CLUSTERING_RECOMMENDATION"):
            continue
        detail = o.get("detail") or ""
        try:
            dj = json.loads(detail)
        except (TypeError, ValueError):
            dj = None
        cols_ = None
        if isinstance(dj, dict):
            for k in ("recommended_clustering_columns", "selected_clustering_columns", "clustering_columns"):
                if dj.get(k) is not None:
                    v = dj[k]
                    cols_ = [c.strip("` ") for c in (v if isinstance(v, list) else re.split(r"[,\s]+", str(v))) if c]
                    break
        out["selection"] = {"operation_type": o["operation_type"], "status": o["status"], "columns": cols_,
                            "detail": dj if isinstance(dj, dict) else str(detail)[:300]}
        break
    return out


def verdict(parsed: dict, local_pick: list[str]) -> tuple[str, str]:
    """(level, message) for the annotation: notice when OPTIMIZE EXTENDED chose or skipped with a reason."""
    if "error" in parsed:
        return "error", parsed["error"]
    sel = parsed["selection"]
    ops = ", ".join(f"{t} {s}" for t, s in parsed["operations"]) or "none"
    if sel is None:
        return "warning", f"no key-selection operation in the output (operations: {ops})"
    if sel["status"] == "SUCCESS" and sel["columns"]:
        same = [c.lower() for c in sel["columns"]] == [c.lower() for c in local_pick]
        lead = sel["columns"][0].lower() == local_pick[0].lower()
        how = "matches the local pick" if same else ("leads with the local pick" if lead else "differs from the local pick")
        return "notice", (f"{sel['operation_type']} chose ({', '.join(sel['columns'])}): {how} "
                          f"({', '.join(local_pick)}); operations: {ops}")
    reason = sel["detail"] if isinstance(sel["detail"], str) else json.dumps(sel["detail"])[:250]
    return "notice", f"{sel['operation_type']} {sel['status']}: {reason}; local pick ({', '.join(local_pick)}); operations: {ops}"


# ---- Databricks SQL (Statement Execution API) -----------------------------------------------------------------

def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@(?!example\.)[\w-]+\.[\w.]+", "<user>", text)
    return re.sub(r"\b\d{7,}\b", "<id>", text).replace("\n", " ")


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


class Warehouse:
    def __init__(self, wh: str, api=_api):
        self.wh, self.api = wh, api

    def run(self, text: str, wait_polls: int = 120) -> tuple[list[str], list[list]]:
        res = self.api("POST", "/api/2.0/sql/statements",
                       {"warehouse_id": self.wh, "statement": text, "wait_timeout": "50s", "on_wait_timeout": "CONTINUE"})
        for _ in range(wait_polls):  # OPTIMIZE EXTENDED waits for the operations it triggers: allow ~10 minutes
            if res["status"]["state"] not in ("PENDING", "RUNNING"):
                break
            time.sleep(5)
            res = self.api("GET", f"/api/2.0/sql/statements/{res['statement_id']}")
        if res["status"]["state"] != "SUCCEEDED":
            msg = res["status"].get("error", {}).get("message", "")
            raise RuntimeError(f"{res['status']['state']}: {msg[:450]}")
        cols = [c["name"] for c in res.get("manifest", {}).get("schema", {}).get("columns", [])]
        return cols, res.get("result", {}).get("data_array", []) or []


def compute_refused(text: str) -> bool:
    t = text.lower()
    return ("feature_disabled" in t or "not active" in t or "cancelled" in t
            or "could not be processed by the warehouse" in t)


def preview_off(text: str) -> bool:
    t = text.lower()
    return ("extended" in t or "predictive optimization" in t or "cluster by auto" in t) and any(
        w in t for w in ("preview", "not enabled", "not supported", "parse_syntax_error", "syntax error", "disabled",
                         "unsupported"))


def run_databricks(api=_api) -> int:
    s = summarise()
    step = "list SQL warehouses"
    try:
        whs = api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={TITLE}::no SQL warehouse in the workspace")
            return 1
        w = Warehouse(next((x for x in whs if x.get("enable_serverless_compute")), whs[0])["id"], api)
        step = "create the table"
        w.run(f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.{SCHEMA} COMMENT 'cloud-microfeatures day 64 scratch'")
        try:
            w.run(create_sql())
            tag = uuid.uuid4().hex[:8]
            step = "run the workload"
            wrong = []
            for q in WORKLOAD:
                _, data = w.run(query_sql(q, tag=tag))
                got = [int(data[0][0]), round(float(data[0][1]), 2)]
                if got != s["answers"][q[0]]:
                    wrong.append(f"{q[0]}: {got} != {s['answers'][q[0]]}")
            if wrong:
                print(f"::error title={TITLE} workload answers differ from local::{'; '.join(wrong)[:800]}")
                return 1
            step = "enable predictive optimization and CLUSTER BY AUTO"
            w.run(f"ALTER TABLE {TABLE} ENABLE PREDICTIVE OPTIMIZATION")
            w.run(f"ALTER TABLE {TABLE} CLUSTER BY AUTO")
            step = "OPTIMIZE EXTENDED"
            t0 = time.time()
            cols, data = w.run(f"OPTIMIZE {TABLE} EXTENDED")
            secs = time.time() - t0
        finally:
            try:
                w.run(f"DROP SCHEMA IF EXISTS {CATALOG}.{SCHEMA} CASCADE")
            except (Refused, RuntimeError) as e:
                print(f"::warning title={TITLE} cleanup::{_redact(str(e))[:300]}")
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={TITLE}::the workspace refused ({msg[:300]}); the local layout model picked "
                  f"({', '.join(s['local_pick'])}) and was checked locally only")
            return 0
        if step != "run the workload" and preview_off(msg):
            print(f"::warning title={TITLE}::{step} is not available ({msg[:300]}); OPTIMIZE EXTENDED is Beta and a "
                  "workspace admin must turn it on on the Previews page. Workload answers "
                  f"{'matched' if step != 'create the table' else 'not checked'}; local pick only")
            return 0
        print(f"::error title={TITLE} {step} failed::{msg[:700]}")
        return 1
    level, msg = verdict(parse_extended(data, cols), s["local_pick"])
    print(f"::{level} title={TITLE}::{len(WORKLOAD)} workload answers equal local; OPTIMIZE EXTENDED took "
          f"{secs:.0f}s: {_redact(msg)[:700]}")
    return 1 if level == "error" else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--databricks":
        raise SystemExit(run_databricks())
    summary = summarise()
    (HERE / "result.json").write_text(json.dumps(
        {"engine": "Python file-pruning model (local) / OPTIMIZE EXTENDED on a serverless SQL warehouse (cloud)",
         **summary}, indent=2) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "answers"}, indent=1))
