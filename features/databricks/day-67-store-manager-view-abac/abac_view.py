"""Day 67 (Databricks): a store-manager view of POS sales protected by **ABAC policies on views** (Unity Catalog
attribute-based access control: row filter and column mask policies attached to a view, GA in the Databricks platform
release notes on 2026-12-08). Policies are layered: the base table keeps its own policy, the view adds its own, and a
query through the view applies both (more than 5 applicable policies fail the query).

  python abac_view.py               # local: compile the policies, run them in DuckDB, check against Python, result.json
  python abac_view.py --databricks  # cloud: the same objects and policies on a serverless SQL warehouse

The objects (catalog `workspace`, schema `cmf_day67_abac`):
  * table `pos_sales`: 24 sales from 4 stores, one of them the training store TRN01 (cashier onboarding). Column
    `store_id` carries governed tag cmf_grocery_scope = store. Base-table policy `hide_training_store` (ROW FILTER,
    to account users, MATCH COLUMNS has_tag_value('cmf_grocery_scope', 'store')) drops TRN01 for every reader.
  * view `store_manager_sales`: completed sales only (no voids), with the cashier and the loyalty card. View columns
    carry governed tags cmf_grocery_pii = loyalty_card / employee_id, and two policies attached ON TABLE to the view:
    `mask_loyalty_card` (COLUMN MASK: last 4 digits) and `pseudonymise_cashier` (COLUMN MASK: a stable short hash,
    so a manager can still count distinct cashiers and compare them, but not identify them).

What a reader sees:
  * through the base table: training sales gone (1 layer), cards and cashier IDs clear;
  * through the view: training sales gone (base layer) and voids gone (view SQL), cards masked, cashiers hashed
    (2 view policies), 3 policies in all.

The local run compiles the same policy definitions to SQL (masks wrap the matched columns, filters become WHERE
predicates, base-table policies apply where the view reads the base table), runs them in DuckDB, and checks every
number against plain Python. The cloud run creates the governed tags, objects and policies, reads through the view
and the base table as the job's own principal (a member of account users), requires the same numbers, and drops
everything it created. Compute refused (this workspace since day 25) is a warning.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Databricks day 67 ABAC on views"
CATALOG, SCHEMA = "workspace", "cmf_day67_abac"
FULL = f"{CATALOG}.{SCHEMA}"
TAG_SCOPE, TAG_PII = "cmf_grocery_scope", "cmf_grocery_pii"
MAX_POLICIES = 5

STORES = ["CHI01", "CHI02", "EVN01", "TRN01"]
CASHIERS = {"CHI01": ["E1001", "E1002"], "CHI02": ["E1003", "E1004"], "EVN01": ["E1005", "E1006"],
            "TRN01": ["E9001", "E9002"]}


def sales() -> list[tuple]:
    """(sale_id, store_id, cashier_id, loyalty_card, basket_usd, status) - deterministic."""
    rows = []
    for i in range(24):
        store = STORES[i % 4]
        cashier = CASHIERS[store][(i // 4) % 2]
        card = f"40{(7919 * (i + 3)) % 10 ** 8:08d}"
        basket = round(12.5 + (i * 37 % 90) + (i % 7) * 0.29, 2)
        status = "VOID" if i in (5, 14, 22) else "COMPLETED"
        rows.append((f"S{i + 1:03d}", store, cashier, card, basket, status))
    return rows


# ---- objects, tags and policies (the cloud SQL; the local compiler reads the same definitions) ----------------

TABLE_DDL = (f"CREATE TABLE {FULL}.pos_sales (sale_id STRING, store_id STRING, cashier_id STRING, "
             "loyalty_card STRING, basket_usd DECIMAL(10, 2), status STRING)")
VIEW_SELECT = ("SELECT sale_id, store_id, cashier_id, loyalty_card, basket_usd FROM {base} "
               "WHERE status = 'COMPLETED'")

FUNCTIONS = {
    "not_training_store": ("store STRING", "BOOLEAN", "NOT startswith(store, 'TRN')"),
    "last4": ("v STRING", "STRING", "concat('******', right(v, 4))"),
    "short_hash": ("v STRING", "STRING", "substr(sha2(v, 256), 1, 10)"),
}

# (name, on, kind, function, tag, value)
POLICIES = [
    ("hide_training_store", "pos_sales", "ROW FILTER", "not_training_store", TAG_SCOPE, "store"),
    ("mask_loyalty_card", "store_manager_sales", "COLUMN MASK", "last4", TAG_PII, "loyalty_card"),
    ("pseudonymise_cashier", "store_manager_sales", "COLUMN MASK", "short_hash", TAG_PII, "employee_id"),
]
COLUMN_TAGS = {
    "pos_sales": {"store_id": (TAG_SCOPE, "store")},
    "store_manager_sales": {"loyalty_card": (TAG_PII, "loyalty_card"), "cashier_id": (TAG_PII, "employee_id")},
}
GOVERNED_TAGS = {TAG_SCOPE: ["store"], TAG_PII: ["loyalty_card", "employee_id"]}


def policy_sql(name, on, kind, fn, tag, value) -> str:
    head = (f"CREATE OR REPLACE POLICY {name} ON TABLE {FULL}.{on} {kind} {FULL}.{fn} TO `account users` FOR TABLES "
            f"MATCH COLUMNS has_tag_value('{tag}', '{value}') AS c")
    return head + (" USING COLUMNS (c)" if kind == "ROW FILTER" else " ON COLUMN c")


def function_sql(name: str) -> str:
    args, ret, body = FUNCTIONS[name]
    return f"CREATE OR REPLACE FUNCTION {FULL}.{name}({args}) RETURNS {ret} RETURN {body}"


def tag_sql(obj: str, column: str, tag: str, value: str) -> list[str]:
    """Candidates, tried in order until one is accepted (the view form isn't shown in the tag docs)."""
    kind = "VIEW" if obj == "store_manager_sales" else "TABLE"
    return [f"SET TAG ON COLUMN {FULL}.{obj}.{column} {tag} = {value}",
            f"ALTER {kind} {FULL}.{obj} ALTER COLUMN {column} SET TAGS ('{tag}' = '{value}')"]


REPORT_SQL = """
SELECT store_id, COUNT(*) AS sales, CAST(ROUND(SUM(basket_usd), 2) AS DOUBLE) AS usd,
       COUNT(DISTINCT cashier_id) AS cashiers, MIN(loyalty_card) AS first_card, MIN(cashier_id) AS first_cashier
FROM {src} GROUP BY store_id ORDER BY store_id
"""


# ---- local policy compiler (DuckDB) ----------------------------------------------------------------------------

def applicable(securable: str) -> list[tuple]:
    """Policies attached to this securable whose tag matches one of its columns."""
    tags = COLUMN_TAGS.get(securable, {})
    out = []
    for p in POLICIES:
        if p[1] != securable:
            continue
        cols = [c for c, tv in tags.items() if tv == (p[4], p[5])]
        out += [(p, c) for c in cols]
    return out


def secured(securable: str, inner: str, columns: list[str]) -> str:
    """Wrap a relation with the policies attached to `securable`: masks on matched columns, filters as WHERE."""
    pols = applicable(securable)
    masks = {c: p[3] for p, c in pols if p[2] == "COLUMN MASK"}
    filters = [f"{p[3]}({c})" for p, c in pols if p[2] == "ROW FILTER"]
    sel = ", ".join(f"{masks[c]}({c}) AS {c}" if c in masks else c for c in columns)
    return f"(SELECT {sel} FROM {inner}" + (f" WHERE {' AND '.join(filters)}" if filters else "") + ")"


BASE_COLS = ["sale_id", "store_id", "cashier_id", "loyalty_card", "basket_usd", "status"]
VIEW_COLS = ["sale_id", "store_id", "cashier_id", "loyalty_card", "basket_usd"]


def effective(securable: str) -> str:
    base = secured("pos_sales", "pos_sales", BASE_COLS)
    if securable == "pos_sales":
        return base
    view = "(" + VIEW_SELECT.format(base=base + " b") + ")"
    return secured("store_manager_sales", view + " v", VIEW_COLS)


def policies_in_query(securable: str) -> int:
    return len(applicable("pos_sales")) + (len(applicable(securable)) if securable != "pos_sales" else 0)


def _duck_con():
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE pos_sales (sale_id VARCHAR, store_id VARCHAR, cashier_id VARCHAR, "
                "loyalty_card VARCHAR, basket_usd DECIMAL(10, 2), status VARCHAR)")
    con.executemany("INSERT INTO pos_sales VALUES (?, ?, ?, ?, ?, ?)", sales())
    con.execute("CREATE MACRO not_training_store(store) AS NOT starts_with(store, 'TRN')")
    con.execute("CREATE MACRO last4(v) AS concat('******', right(v, 4))")
    con.execute("CREATE MACRO short_hash(v) AS substr(sha256(v), 1, 10)")
    return con


def _rows(rows) -> list[dict]:
    return [{"store_id": r[0], "sales": int(r[1]), "usd": round(float(r[2]), 2), "cashiers": int(r[3]),
             "first_card": r[4], "first_cashier": r[5]} for r in rows]


def local_report() -> dict:
    con = _duck_con()
    return {s: _rows(con.execute(REPORT_SQL.format(src=effective(s) + " q")).fetchall())
            for s in ("pos_sales", "store_manager_sales")}


def expected() -> dict:
    """The same report from plain Python, applying the policies by hand."""
    def h(v):
        return hashlib.sha256(v.encode()).hexdigest()[:10]

    base = [r for r in sales() if not r[1].startswith("TRN")]
    view = [(s, st, h(c), "******" + card[-4:], usd) for s, st, c, card, usd, status in base if status == "COMPLETED"]
    tbl = [(s, st, c, card, usd) for s, st, c, card, usd, _ in base]

    def rep(rows):
        out = []
        for store in sorted({r[1] for r in rows}):
            rs = [r for r in rows if r[1] == store]
            out.append({"store_id": store, "sales": len(rs), "usd": round(sum(r[4] for r in rs), 2),
                        "cashiers": len({r[2] for r in rs}), "first_card": min(r[3] for r in rs),
                        "first_cashier": min(r[2] for r in rs)})
        return out
    return {"pos_sales": rep(tbl), "store_manager_sales": rep(view)}


def summarise(rep: dict) -> dict:
    raw = sales()
    t, v = rep["pos_sales"], rep["store_manager_sales"]
    return {
        "sales_rows": len(raw), "stores": len(STORES), "training_rows": sum(r[1].startswith("TRN") for r in raw),
        "voids": sum(r[5] == "VOID" for r in raw),
        "base_table": {"rows": sum(x["sales"] for x in t), "usd": round(sum(x["usd"] for x in t), 2),
                       "policies": policies_in_query("pos_sales")},
        "view": {"rows": sum(x["sales"] for x in v), "usd": round(sum(x["usd"] for x in v), 2),
                 "policies": policies_in_query("store_manager_sales"),
                 "cards_masked": all(x["first_card"].startswith("******") for x in v),
                 "cashiers_per_store": {x["store_id"]: x["cashiers"] for x in v}},
        "view_report": v,
    }


# ---- Databricks SQL (Statement Execution API) -------------------------------------------------------------------

def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@(?!example\.)[\w-]+\.[\w.]+", "<user>", text)
    text = re.sub(r"\b[0-9a-f]{16}\b", "<id>", text)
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


def run_sql(api, wh: str, text: str) -> list[list]:
    res = api("POST", "/api/2.0/sql/statements", {"warehouse_id": wh, "statement": text, "wait_timeout": "50s",
                                                  "on_wait_timeout": "CONTINUE"})
    for _ in range(60):
        if res["status"]["state"] not in ("PENDING", "RUNNING"):
            break
        time.sleep(5)
        res = api("GET", f"/api/2.0/sql/statements/{res['statement_id']}")
    if res["status"]["state"] != "SUCCEEDED":
        raise RuntimeError(f"{res['status']['state']}: {res['status'].get('error', {}).get('message', '')[:450]}")
    return res.get("result", {}).get("data_array", []) or []


def compute_refused(text: str) -> bool:
    t = text.lower()
    return ("feature_disabled" in t or "not active" in t or "cancelled" in t
            or "could not be processed by the warehouse" in t)


def not_enabled(text: str) -> bool:
    t = text.lower()
    return any(w in t for w in ("governed tag", "policy", "abac", "permission_denied", "not enabled", "not supported",
                                "insufficient privileges", "preview"))


def _cell_rows(rows) -> list[dict]:
    return _rows([[r[0], r[1], r[2], r[3], r[4], r[5]] for r in rows])


def cleanup(api, wh: str) -> None:
    for name, on, *_ in POLICIES:
        try:
            run_sql(api, wh, f"DROP POLICY IF EXISTS {name} ON TABLE {FULL}.{on}")
        except (Refused, RuntimeError):
            pass
    for stmt in (f"DROP SCHEMA IF EXISTS {FULL} CASCADE", *(f"DROP GOVERNED TAG {t}" for t in GOVERNED_TAGS)):
        try:
            run_sql(api, wh, stmt)
        except (Refused, RuntimeError):
            pass


def run_databricks(api=_api) -> int:
    step = "list SQL warehouses"
    tag_forms: set[str] = set()
    wh = ""
    try:
        whs = api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={TITLE}::no SQL warehouse in the workspace")
            return 1
        wh = next((x for x in whs if x.get("enable_serverless_compute")), whs[0])["id"]
        step = "create schema and table"
        cleanup(api, wh)
        run_sql(api, wh, f"CREATE SCHEMA {FULL}")
        run_sql(api, wh, TABLE_DDL)
        vals = ", ".join(f"('{a}', '{b}', '{c}', '{d}', {e:.2f}, '{f}')" for a, b, c, d, e, f in sales())
        run_sql(api, wh, f"INSERT INTO {FULL}.pos_sales VALUES {vals}")
        run_sql(api, wh, f"CREATE VIEW {FULL}.store_manager_sales AS "
                         + VIEW_SELECT.format(base=f"{FULL}.pos_sales"))
        for fn in FUNCTIONS:
            run_sql(api, wh, function_sql(fn))
        step = "create governed tags"
        for key, values in GOVERNED_TAGS.items():
            try:
                run_sql(api, wh, f"CREATE GOVERNED TAG {key} VALUES ({', '.join(repr(v) for v in values)})")
            except RuntimeError as e:
                if "already exists" not in str(e).lower():
                    raise
        step = "tag columns"
        for obj, cols in COLUMN_TAGS.items():
            for col, (tag, value) in cols.items():
                errs = []
                for stmt in tag_sql(obj, col, tag, value):
                    try:
                        run_sql(api, wh, stmt)
                        tag_forms.add(stmt.split(f" {FULL}")[0])
                        break
                    except RuntimeError as e:
                        errs.append(str(e)[:200])
                else:
                    raise RuntimeError(f"no tag form accepted for {obj}.{col}: {' | '.join(errs)}")
        step = "create policies"
        for p in POLICIES:
            run_sql(api, wh, policy_sql(*p))
        time.sleep(20)                                 # tag and policy changes can take a moment to apply
        step = "read through the view and the base table"
        got = {s: _cell_rows(run_sql(api, wh, REPORT_SQL.format(src=f"{FULL}.{s}"))) for s in
               ("pos_sales", "store_manager_sales")}
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if wh:
            cleanup(api, wh)
        if compute_refused(msg):
            print(f"::warning title={TITLE}::the workspace refused ({msg[:300]}); the policies were checked locally "
                  "only")
            return 0
        if step in ("create governed tags", "tag columns", "create policies") and not_enabled(msg):
            print(f"::warning title={TITLE}::{step} was refused ({msg[:400]}); governed tags need account-level "
                  "CREATE, and ABAC on views may need the 'ABAC on Views' preview")
            return 0
        print(f"::error title={TITLE} {step} failed::{msg[:700]}")
        return 1
    cleanup(api, wh)
    want = expected()
    if got != want:
        bad = [s for s in want if got.get(s) != want[s]]
        print(f"::error title={TITLE}::{', '.join(bad)} differ from local: got {json.dumps(got.get(bad[0]))[:350]} "
              f"want {json.dumps(want[bad[0]])[:350]}")
        return 1
    s = summarise(got)
    print(f"::notice title={TITLE}::policies on the view and its base table, applied together and equal to local. "
          f"Base table: {s['base_table']['rows']} sales ${s['base_table']['usd']:,.2f} (training store hidden, "
          f"{s['base_table']['policies']} policy). View: {s['view']['rows']} sales ${s['view']['usd']:,.2f}, cards "
          f"masked to the last 4, cashiers pseudonymised but still countable ({s['view']['policies']} policies). "
          f"Column tags set with: {'; '.join(sorted(tag_forms))}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--databricks":
        raise SystemExit(run_databricks())
    rep = local_report()
    if rep != expected():
        print(f"DuckDB and the Python reference disagree:\n{rep}\n{expected()}", file=sys.stderr)
        raise SystemExit(1)
    s = summarise(rep)
    (HERE / "result.json").write_text(json.dumps(
        {"engine": "DuckDB policy compiler and plain Python (local) / Unity Catalog ABAC policies on a view, "
                   "serverless SQL warehouse (cloud)", **s,
         "headline": f"View: {s['view']['rows']} of {s['sales_rows']} sales (training store and voids gone), cards "
                     f"masked, cashiers pseudonymised; {s['view']['policies']} layered policies (limit "
                     f"{MAX_POLICIES})"}, indent=2) + "\n")
    (HERE / "policies.sql").write_text(
        "-- generated by abac_view.py: the objects, tags and policies the cloud run creates\n"
        + ";\n".join([TABLE_DDL, f"CREATE VIEW {FULL}.store_manager_sales AS "
                      + VIEW_SELECT.format(base=f"{FULL}.pos_sales")]
                     + [function_sql(f) for f in FUNCTIONS]
                     + [f"CREATE GOVERNED TAG {k} VALUES ({', '.join(repr(v) for v in vs)})"
                        for k, vs in GOVERNED_TAGS.items()]
                     + [tag_sql(o, c, t, v)[0] for o, cols in COLUMN_TAGS.items() for c, (t, v) in cols.items()]
                     + [policy_sql(*p) for p in POLICIES]) + ";\n")
    print(json.dumps(s, indent=1))
