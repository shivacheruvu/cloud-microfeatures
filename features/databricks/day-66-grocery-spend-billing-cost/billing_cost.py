"""Day 66 (Databricks): what the grocery analytics platform really cost per month and per team, in dollars after
discounts, from the cost system table system.billing.cost (Beta, Databricks platform release notes 2026-12-04).

  python billing_cost.py               # local DuckDB run on look-alike system.billing.usage / cost; writes result.json
  python billing_cost.py --databricks  # cloud run on a serverless SQL warehouse (Statement Execution API)

system.billing.cost has one row per cost record: a USAGE row per usage record, an ADD_ON row per add-on charge, and
RETRACTION / RESTATEMENT rows for corrections (rows are never overwritten). It carries list_cost, the discounts
applied (applicable_discounts: Promotional, then Contractual, each a fraction) and effective_cost after them, and joins
to system.billing.usage on related_usage_record_id = record_id for tags and job details.

The local month (synthetic, Oct-Nov 2026, three teams' grocery workloads tagged team=...) plants the three things a
hand-rolled cost report gets wrong:
  * discounts compound: 20% promotional then 10% contractual is 28% off, not 30%;
  * add-ons are their own rows (an enhanced-security add-on on the job usage);
  * one usage record was corrected: its RETRACTION cancels the original and its RESTATEMENT holds the right cost, so
    summing every row gives the corrected total and filtering record_type = 'ORIGINAL' over-counts.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Databricks day 66 system.billing.cost"
PROMO, CONTRACT = 0.20, 0.10
ADD_ON_RATE = 0.15

# usage records: (record_id, usage_date, product, sku, team, dbus, list $/DBU)
USAGE = [
    ("u01", "2026-10-03", "SQL", "PREMIUM_SERVERLESS_SQL_COMPUTE", "merchandising", 18.0, 0.70),
    ("u02", "2026-10-10", "JOBS", "PREMIUM_JOBS_SERVERLESS_COMPUTE", "supply_chain", 40.0, 0.35),
    ("u03", "2026-10-17", "SQL", "PREMIUM_SERVERLESS_SQL_COMPUTE", "finance", 12.0, 0.70),
    ("u04", "2026-10-24", "JOBS", "PREMIUM_JOBS_SERVERLESS_COMPUTE", "supply_chain", 36.0, 0.35),
    ("u05", "2026-10-31", "SQL", "PREMIUM_SERVERLESS_SQL_COMPUTE", "merchandising", 10.0, 0.70),
    ("u06", "2026-11-07", "SQL", "PREMIUM_SERVERLESS_SQL_COMPUTE", "finance", 22.0, 0.70),
    ("u07", "2026-11-14", "JOBS", "PREMIUM_JOBS_SERVERLESS_COMPUTE", "supply_chain", 50.0, 0.35),
    ("u08", "2026-11-21", "SQL", "PREMIUM_SERVERLESS_SQL_COMPUTE", "merchandising", 26.0, 0.70),
    ("u09", "2026-11-26", "MODEL_SERVING", "PREMIUM_SERVERLESS_REAL_TIME_INFERENCE", "merchandising", 8.0, 0.07),
    ("u10", "2026-11-28", "JOBS", "PREMIUM_JOBS_SERVERLESS_COMPUTE", "supply_chain", 30.0, 0.35),
]
PROMO_UNTIL = "2026-10-31"          # the promotional discount covers October only; the contract covers both months
ADD_ON_PRODUCTS = {"JOBS"}           # enhanced security add-on applies to job usage
CORRECTED = ("u07", 44.0)            # u07 was metered at 50 DBUs, restated at 44


def _discounts(date: str) -> list[tuple[str, float]]:
    return ([("Promotional", PROMO)] if date <= PROMO_UNTIL else []) + [("Contractual", CONTRACT)]


def _effective(list_cost: float, discounts: list[tuple[str, float]]) -> float:
    eff = list_cost
    for _, v in discounts:          # Promotional first, then Contractual: they compound
        eff *= 1 - v
    return eff


def cost_rows() -> list[dict]:
    rows, n = [], 0

    def add(rel, date, product, sku, charge, rtype, lst, disc):
        nonlocal n
        n += 1
        rows.append({"record_id": f"c{n:02d}", "related_usage_record_id": rel, "usage_date": date,
                     "billing_origin_product": product, "sku_name": sku, "charge_type": charge, "record_type": rtype,
                     "list_cost": round(lst, 4), "applicable_discounts": disc,
                     "effective_cost": round(_effective(lst, disc), 4)})

    for rid, date, product, sku, _, dbus, price in USAGE:
        disc = _discounts(date)
        add(rid, date, product, sku, "USAGE", "ORIGINAL", dbus * price, disc)
        if product in ADD_ON_PRODUCTS:
            add(rid, date, product, "PREMIUM_ENHANCED_SECURITY_ADD_ON", "ADD_ON", "ORIGINAL", dbus * price * ADD_ON_RATE,
                disc)
        if rid == CORRECTED[0]:
            fixed = CORRECTED[1]
            add(rid, date, product, sku, "USAGE", "RETRACTION", -dbus * price, disc)
            add(rid, date, product, sku, "USAGE", "RESTATEMENT", fixed * price, disc)
            add(rid, date, product, "PREMIUM_ENHANCED_SECURITY_ADD_ON", "ADD_ON", "RETRACTION",
                -dbus * price * ADD_ON_RATE, disc)
            add(rid, date, product, "PREMIUM_ENHANCED_SECURITY_ADD_ON", "ADD_ON", "RESTATEMENT",
                fixed * price * ADD_ON_RATE, disc)
    return rows


# ---- the report queries (same text runs in DuckDB and on Databricks SQL; {cost} / {usage} are table names) ----
MONTHLY_SQL = """
SELECT date_trunc('month', usage_start_time)::DATE AS month,
       ROUND(SUM(list_cost), 2) AS list_usd,
       ROUND(SUM(effective_cost), 2) AS effective_usd,
       ROUND(SUM(CASE WHEN charge_type = 'ADD_ON' THEN effective_cost ELSE 0 END), 2) AS add_on_usd,
       ROUND(SUM(CASE WHEN record_type = 'ORIGINAL' THEN effective_cost ELSE 0 END), 2) AS originals_only_usd
FROM {cost}
WHERE usage_start_time >= {since}
GROUP BY 1 ORDER BY 1
"""

TEAM_SQL = """
SELECT COALESCE(u.custom_tags['team'], '(untagged)') AS team,
       ROUND(SUM(c.list_cost), 2) AS list_usd,
       ROUND(SUM(c.effective_cost), 2) AS effective_usd
FROM {cost} c JOIN {usage} u ON c.related_usage_record_id = u.record_id
WHERE c.usage_start_time >= {since}
GROUP BY 1 ORDER BY effective_usd DESC
"""

# every row with discounts: effective_cost must equal list_cost x (1 - Promotional) x (1 - Contractual)
DISCOUNT_CHECK_SQL = """
WITH d AS (
  SELECT record_id, list_cost, effective_cost,
         COALESCE(MAX(CASE WHEN x.name = 'Promotional' THEN x.value END), 0) AS promo,
         COALESCE(MAX(CASE WHEN x.name = 'Contractual' THEN x.value END), 0) AS contract
  FROM (SELECT record_id, list_cost, effective_cost, explode(applicable_discounts) AS x
        FROM {cost} WHERE usage_start_time >= {since} AND applicable_discounts IS NOT NULL) t
  GROUP BY record_id, list_cost, effective_cost)
SELECT COUNT(*) AS discounted_rows,
       COUNT_IF(ABS(effective_cost - list_cost * (1 - promo) * (1 - contract)) > 0.01) AS compound_mismatches,
       COUNT_IF(ABS(effective_cost - list_cost * (1 - promo - contract)) > 0.01) AS additive_mismatches
FROM d
"""


def queries(cost: str, usage: str, since: str) -> dict[str, str]:
    return {k: q.format(cost=cost, usage=usage, since=since)
            for k, q in (("monthly", MONTHLY_SQL), ("teams", TEAM_SQL), ("discounts", DISCOUNT_CHECK_SQL))}


def duckdb_tables(con) -> None:
    con.execute("CREATE SCHEMA billing")
    con.execute("CREATE TABLE billing.usage (record_id VARCHAR, usage_date DATE, billing_origin_product VARCHAR, "
                "sku_name VARCHAR, usage_quantity DOUBLE, custom_tags MAP(VARCHAR, VARCHAR))")
    for rid, date, product, sku, team, dbus, _ in USAGE:
        con.execute("INSERT INTO billing.usage VALUES (?, ?, ?, ?, ?, MAP(['team'], [?]))",
                    [rid, date, product, sku, dbus, team])
    con.execute("CREATE TABLE billing.cost (record_id VARCHAR, related_usage_record_id VARCHAR, charge_type VARCHAR, "
                "record_type VARCHAR, usage_start_time TIMESTAMP, billing_origin_product VARCHAR, sku_name VARCHAR, "
                "currency_code VARCHAR, list_cost DECIMAL(18, 4), "
                "applicable_discounts STRUCT(name VARCHAR, value DECIMAL(6, 4))[], effective_cost DECIMAL(18, 4))")
    for r in cost_rows():
        con.execute("INSERT INTO billing.cost VALUES (?, ?, ?, ?, ?, ?, ?, 'USD', ?, ?, ?)",
                    [r["record_id"], r["related_usage_record_id"], r["charge_type"], r["record_type"],
                     r["usage_date"], r["billing_origin_product"], r["sku_name"], r["list_cost"],
                     [{"name": n, "value": v} for n, v in r["applicable_discounts"]] or None, r["effective_cost"]])


def _duck(sql: str) -> str:
    return sql.replace("explode(", "unnest(").replace("COUNT_IF(", "count_if(")


def local_report() -> dict:
    import duckdb
    con = duckdb.connect()
    duckdb_tables(con)
    q = queries("billing.cost", "billing.usage", "DATE '2026-10-01'")
    months = con.execute(_duck(q["monthly"])).fetchall()
    teams = con.execute(_duck(q["teams"])).fetchall()
    disc = con.execute(_duck(q["discounts"])).fetchone()
    return {
        "months": [{"month": str(m), "list_usd": float(l), "effective_usd": float(e), "add_on_usd": float(a),
                    "originals_only_usd": float(o)} for m, l, e, a, o in months],
        "teams": [{"team": t, "list_usd": float(l), "effective_usd": float(e)} for t, l, e in teams],
        "discounted_rows": int(disc[0]), "compound_mismatches": int(disc[1]), "additive_mismatches": int(disc[2]),
    }


def expected() -> dict:
    """the same numbers from plain Python over the generated rows (no SQL)"""
    rows = cost_rows()
    team = {rid: t for rid, _, _, _, t, _, _ in USAGE}
    months: dict[str, dict] = {}
    for r in rows:
        m = months.setdefault(r["usage_date"][:7] + "-01", {"list": 0.0, "eff": 0.0, "add": 0.0, "orig": 0.0})
        m["list"] += r["list_cost"]
        m["eff"] += r["effective_cost"]
        m["add"] += r["effective_cost"] if r["charge_type"] == "ADD_ON" else 0
        m["orig"] += r["effective_cost"] if r["record_type"] == "ORIGINAL" else 0
    teams: dict[str, list] = {}
    for r in rows:
        t = teams.setdefault(team[r["related_usage_record_id"]], [0.0, 0.0])
        t[0] += r["list_cost"]
        t[1] += r["effective_cost"]
    additive = sum(abs(r["effective_cost"] - r["list_cost"] * (1 - sum(v for _, v in r["applicable_discounts"])))
                   > 0.01 for r in rows if len(r["applicable_discounts"]) > 1)
    return {
        "months": [{"month": k, "list_usd": round(v["list"], 2), "effective_usd": round(v["eff"], 2),
                    "add_on_usd": round(v["add"], 2), "originals_only_usd": round(v["orig"], 2)}
                   for k, v in sorted(months.items())],
        "teams": [{"team": k, "list_usd": round(v[0], 2), "effective_usd": round(v[1], 2)}
                  for k, v in sorted(teams.items(), key=lambda kv: -kv[1][1])],
        "discounted_rows": len(rows), "compound_mismatches": 0, "additive_mismatches": additive,
    }


def summarise(rep: dict) -> dict:
    lst = round(sum(m["list_usd"] for m in rep["months"]), 2)
    eff = round(sum(m["effective_usd"] for m in rep["months"]), 2)
    orig = round(sum(m["originals_only_usd"] for m in rep["months"]), 2)
    return {"cost_rows": len(cost_rows()), "usage_records": len(USAGE), **rep,
            "list_usd": lst, "effective_usd": eff, "saved_usd": round(lst - eff, 2),
            "originals_only_overcount_usd": round(orig - eff, 2)}


# ---- Databricks SQL (Statement Execution API) -----------------------------------------------------------------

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


def table_unavailable(text: str) -> bool:
    t = text.lower()
    return ("billing" in t or "table_or_view_not_found" in t) and any(
        w in t for w in ("not found", "not_found", "permission", "does not exist", "insufficient", "denied"))


def _num(v) -> float:
    return float(v) if v not in (None, "") else 0.0


def run_databricks(api=_api) -> int:
    step = "list SQL warehouses"
    try:
        whs = api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={TITLE}::no SQL warehouse in the workspace")
            return 1
        wh = next((x for x in whs if x.get("enable_serverless_compute")), whs[0])["id"]
        step = "read system.billing.cost"
        q = queries("system.billing.cost", "system.billing.usage", "current_date() - INTERVAL 60 DAYS")
        months = run_sql(api, wh, q["monthly"])
        teams = run_sql(api, wh, q["teams"])
        disc = run_sql(api, wh, q["discounts"])
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={TITLE}::the workspace refused ({msg[:300]}); the cost report was checked "
                  "locally only")
            return 0
        if step == "read system.billing.cost" and table_unavailable(msg):
            print(f"::warning title={TITLE}::system.billing.cost is not readable here ({msg[:300]}); it is Beta "
                  "(account admin enables the Cost System Table preview) and admin-only by default")
            return 0
        print(f"::error title={TITLE} {step} failed::{msg[:700]}")
        return 1
    rows, bad = (int(_num(v)) for v in (disc[0][:2] if disc else (0, 0)))
    if bad:
        print(f"::error title={TITLE}::{bad} of {rows} discounted cost rows don't satisfy effective = list x "
              "(1 - Promotional) x (1 - Contractual), against the documented discount math")
        return 1
    m = "; ".join(f"{r[0]} list ${_num(r[1]):.2f} effective ${_num(r[2]):.2f} (add-ons ${_num(r[3]):.2f})"
                  for r in months) or "no cost rows in the last 60 days"
    t = "; ".join(f"{r[0]} ${_num(r[2]):.2f}" for r in teams[:5]) or "none"
    print(f"::notice title={TITLE}::read system.billing.cost for the last 60 days. By month: {m}. By team tag "
          f"(effective): {t}. Discount math holds on {rows} discounted rows."[:900])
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
        {"engine": "DuckDB look-alike system.billing.cost + usage and plain Python (local) / system.billing.cost on a "
                   "serverless SQL warehouse (cloud)", **s,
         "headline": f"Oct-Nov: ${s['list_usd']:,.2f} at list, ${s['effective_usd']:,.2f} after compounding "
                     f"discounts; summing only ORIGINAL rows would over-count ${s['originals_only_overcount_usd']:.2f}"
                     f", additive discount math is wrong on {s['additive_mismatches']} of {s['discounted_rows']} rows"},
        indent=2) + "\n")
    print(json.dumps(s, indent=1))
