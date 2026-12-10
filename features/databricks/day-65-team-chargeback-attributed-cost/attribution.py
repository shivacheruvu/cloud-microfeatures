"""Day 65 (Databricks): charge the grocery analytics SQL warehouse back to the merchandising, supply-chain and
finance teams with the attributed cost system table, system.billing.attributed_cost (Beta, Databricks platform
release notes 2026-12-08).

  python attribution.py                # local: model the documented attribution method on a synthetic morning,
                                       # build system.billing.usage / attributed_cost look-alikes in DuckDB, run
                                       # chargeback.sql on them; writes result.json
  python attribution.py --databricks   # serverless SQL warehouse via the Statement Execution API: run one tagged
                                       # grocery query per team (their cost lands in the table within ~24 h), then
                                       # run chargeback.sql and the billed-vs-attributed check on the real tables

The documented method, modelled here (Databricks does not meter single queries, so this is an estimate):
  1. for each warehouse billing period in system.billing.usage, find the queries that ran in it;
  2. split the period's billed usage across them in proportion to task execution time (a query spanning periods
     gets a share of each);
  3. cap a query's share at one cluster's usage over the query's duration;
  4. time the warehouse was up with no query running stays unattributed (it is only in system.billing.usage).
So attributed DBUs <= billed DBUs per warehouse, and chargeback.sql spreads the idle remainder over teams in
proportion to their active DBUs so the team totals add up to the bill.

Databricks access comes from DATABRICKS_HOST / DATABRICKS_TOKEN (GitHub Actions secrets). The hostname, user names
and warehouse IDs are never printed; only team names and totals.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Databricks day 65"
DAY = dt.date(2026, 12, 8)
WAREHOUSE, WORKSPACE = "wh-grocery", "ws-1"
RATE = 4.0               # DBU per hour for one 2X-Small cluster
LIST_PRICE = 0.70        # illustrative list price per DBU (serverless SQL); the cloud table carries the real one
PERIODS = [(8 * 60, 9 * 60), (9 * 60, 10 * 60), (10 * 60, 11 * 60), (11 * 60, 12 * 60)]   # hourly, minutes
UPTIME = [(8 * 60, 10 * 60 + 30), (11 * 60, 12 * 60)]   # auto-stopped 10:30-11:00
# (statement, team, start minute, end minute, task seconds). Task time can exceed wall time (parallel tasks).
QUERIES = [
    ("q01", "merchandising", 8 * 60 + 5, 8 * 60 + 9, 600),     # weekly promo lift by department
    ("q02", "merchandising", 8 * 60 + 20, 8 * 60 + 22, 150),
    ("q03", "supply_chain", 8 * 60 + 40, 9 * 60 + 25, 2400),   # store replenishment run, spans two periods
    ("q04", "finance", 8 * 60 + 50, 8 * 60 + 52, 90),
    ("q05", "finance", 9 * 60 + 10, 9 * 60 + 11, 30),
    ("q06", "merchandising", 9 * 60 + 15, 9 * 60 + 18, 3600),  # heavy and short: hits the one-cluster cap
    ("q07", "supply_chain", 9 * 60 + 45, 9 * 60 + 50, 300),
    ("q08", "finance", 10 * 60 + 2, 10 * 60 + 14, 900),        # month-to-date margin
    ("q09", "merchandising", 10 * 60 + 5, 10 * 60 + 7, 120),
    ("q10", "supply_chain", 11 * 60 + 3, 11 * 60 + 6, 240),
    ("q11", "finance", 11 * 60 + 30, 11 * 60 + 41, 700),
    ("q12", "supply_chain", 11 * 60 + 50, 11 * 60 + 52, 60),
]
TEAMS = ["merchandising", "supply_chain", "finance"]


def _overlap(a: tuple, b: tuple) -> int:
    return max(0, min(a[1], b[1]) - max(a[0], b[0]))


def _union_len(intervals: list[tuple]) -> int:
    total, end = 0, None
    for s, e in sorted(intervals):
        if end is None or s > end:
            total += e - s
            end = e
        elif e > end:
            total += e - end
            end = e
    return total


def billing_usage() -> list[dict]:
    rows = []
    for p in PERIODS:
        up = sum(_overlap(p, u) for u in UPTIME)
        if up:
            rows.append({"period": p, "up_minutes": up, "usage_quantity": RATE * up / 60})
    return rows


def attribute() -> dict:
    """returns {statement: active DBUs} plus per-period detail, following the four documented steps"""
    active = {q[0]: 0.0 for q in QUERIES}
    detail, capped = [], set()
    for b in billing_usage():
        p = b["period"]
        running = [q for q in QUERIES if _overlap(p, (q[2], q[3]))]
        if not running:
            detail.append({"period": p, "billed": b["usage_quantity"], "attributed": 0.0})
            continue
        busy = _union_len([(max(p[0], q[2]), min(p[1], q[3])) for q in running])
        attributable = b["usage_quantity"] * busy / b["up_minutes"]                 # step 4: idle stays out
        task = {q[0]: q[4] * _overlap(p, (q[2], q[3])) / (q[3] - q[2]) for q in running}   # step 2
        total_task = sum(task.values())
        got = 0.0
        for q in running:
            share = attributable * task[q[0]] / total_task
            cap = RATE * _overlap(p, (q[2], q[3])) / 60                             # step 3: one cluster
            if share > cap:
                share = cap
                capped.add(q[0])
            active[q[0]] += share
            got += share
        detail.append({"period": p, "billed": b["usage_quantity"], "attributed": got})
    return {"active": active, "periods": detail, "capped": sorted(capped)}


def _ts(minute: int) -> str:
    return f"{DAY.isoformat()} {minute // 60:02d}:{minute % 60:02d}:00"


def duckdb_tables(con, attr: dict) -> None:
    """system.billing.usage / attributed_cost look-alikes with the columns chargeback.sql reads"""
    con.execute("CREATE TABLE billing_usage (workspace_id VARCHAR, usage_date DATE, billing_origin_product VARCHAR, "
                "usage_metadata STRUCT(warehouse_id VARCHAR), usage_start_time TIMESTAMP, usage_quantity DOUBLE)")
    for b in billing_usage():
        con.execute("INSERT INTO billing_usage VALUES (?, ?, 'SQL', {'warehouse_id': ?}, ?, ?)",
                    [WORKSPACE, DAY, WAREHOUSE, _ts(b["period"][0]), b["usage_quantity"]])
    con.execute("CREATE TABLE attributed_cost (record_id VARCHAR, workspace_id VARCHAR, usage_date DATE, "
                "start_time TIMESTAMP, end_time TIMESTAMP, usage_unit VARCHAR, "
                "usage_metadata STRUCT(sql STRUCT(statement_id VARCHAR, warehouse_id VARCHAR)), "
                "granular_tags STRUCT(query_tags MAP(VARCHAR, VARCHAR)), "
                "active_usage_quantity DOUBLE, active_usage_list_cost DOUBLE, billing_origin_product VARCHAR)")
    for sid, team, s, e, _ in QUERIES:
        a = attr["active"][sid]
        con.execute("INSERT INTO attributed_cost VALUES (?, ?, ?, ?, ?, 'DBU', "
                    "{'sql': {'statement_id': ?, 'warehouse_id': ?}}, {'query_tags': MAP(['team'], [?])}, ?, ?, 'SQL')",
                    [f"cpq_{sid}", WORKSPACE, DAY, _ts(s), _ts(e), sid, WAREHOUSE, team, a, a * LIST_PRICE])


def chargeback_sql(usage: str, attributed: str, since: str) -> str:
    return (HERE / "chargeback.sql").read_text().replace("{usage}", usage).replace(
        "{attributed}", attributed).replace("{since}", since)


def local_chargeback() -> dict:
    import duckdb
    con = duckdb.connect()
    attr = attribute()
    duckdb_tables(con, attr)
    rows = con.execute(chargeback_sql("billing_usage", "attributed_cost", f"DATE '{DAY.isoformat()}'")).fetchall()
    return {"attr": attr, "teams": [{"team": t, "queries": int(n), "active_dbus": round(float(a), 4),
                                     "charged_dbus": round(float(c), 4)} for t, n, a, c in rows]}


def summarise() -> dict:
    lc = local_chargeback()
    attr, teams = lc["attr"], lc["teams"]
    billed = sum(b["usage_quantity"] for b in billing_usage())
    active = sum(attr["active"].values())
    naive = {t: sum(1 for q in QUERIES if q[1] == t) for t in TEAMS}
    return {
        "warehouse_dbu_per_hour": RATE, "billing_periods": len(billing_usage()), "queries": len(QUERIES),
        "billed_dbus": round(billed, 4), "attributed_dbus": round(active, 4),
        "unattributed_idle_dbus": round(billed - active, 4),
        "attributed_share": round(active / billed, 3),
        "capped_at_one_cluster": attr["capped"],
        "teams": teams,
        "charged_total_dbus": round(sum(t["charged_dbus"] for t in teams), 4),
        "split_by_query_count_instead": {t: round(billed * n / len(QUERIES), 4) for t, n in naive.items()},
        "illustrative_list_price_per_dbu": LIST_PRICE,
    }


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


class Warehouse:
    def __init__(self, wh: str, api=_api):
        self.wh, self.api = wh, api

    def run(self, text: str, tags: list[dict] | None = None) -> tuple[list[str], list[list]]:
        body = {"warehouse_id": self.wh, "statement": text, "wait_timeout": "50s", "on_wait_timeout": "CONTINUE"}
        if tags:
            body["query_tags"] = tags
        res = self.api("POST", "/api/2.0/sql/statements", body)
        for _ in range(60):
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


def table_unavailable(text: str) -> bool:
    t = text.lower()
    return ("attributed_cost" in t or "system.billing" in t or "table_or_view_not_found" in t) and any(
        w in t for w in ("not found", "not_found", "permission", "does not exist", "insufficient", "denied"))


# one small grocery question per team, tagged so its cost is attributed to the team in tomorrow's table
TEAM_QUERIES = {
    "merchandising": "SELECT dept, SUM(units) AS units FROM VALUES ('produce', 12), ('dairy', 7), ('produce', 5) "
                     "AS t(dept, units) GROUP BY dept ORDER BY dept",
    "supply_chain": "SELECT store, MAX(days_of_cover) AS worst FROM VALUES ('chi', 2.5), ('den', 4.0), ('chi', 3.0) "
                    "AS t(store, days_of_cover) GROUP BY store ORDER BY store",
    "finance": "SELECT ROUND(SUM(net) / SUM(gross), 3) AS margin FROM VALUES (100.0, 31.0), (80.0, 22.0) "
               "AS t(gross, net)",
}
TEAM_ANSWERS = {"merchandising": [["dairy", "7"], ["produce", "17"]], "supply_chain": [["chi", "3.0"], ["den", "4.0"]],
                "finance": [["0.294"]]}
SINCE = "current_date() - INTERVAL 30 DAYS"
CHECK_SQL = f"""
WITH billed AS (
  SELECT usage_metadata.warehouse_id AS warehouse_id, SUM(usage_quantity) AS billed
  FROM system.billing.usage
  WHERE usage_date >= {SINCE} AND billing_origin_product = 'SQL' AND usage_metadata.warehouse_id IS NOT NULL
  GROUP BY 1),
attributed AS (
  SELECT usage_metadata.sql.warehouse_id AS warehouse_id, SUM(active_usage_quantity) AS active, COUNT(*) AS queries
  FROM system.billing.attributed_cost WHERE usage_date >= {SINCE} GROUP BY 1)
SELECT COUNT(*) AS warehouses, COALESCE(SUM(b.billed), 0) AS billed, COALESCE(SUM(a.active), 0) AS active,
       COALESCE(SUM(a.queries), 0) AS queries, COUNT_IF(COALESCE(a.active, 0) > b.billed + 1e-6) AS over_billed
FROM billed b LEFT JOIN attributed a ON a.warehouse_id = b.warehouse_id
"""


def _num(v) -> float:
    return float(v) if v not in (None, "") else 0.0


def run_databricks(api=_api) -> int:
    step = "list SQL warehouses"
    try:
        whs = api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={TITLE}::no SQL warehouse in the workspace")
            return 1
        w = Warehouse(next((x for x in whs if x.get("enable_serverless_compute")), whs[0])["id"], api)
        step = "run the tagged team queries"
        for team, q in TEAM_QUERIES.items():
            _, data = w.run(q, tags=[{"key": "team", "value": team}, {"key": "feature", "value": "day65"}])
            if [[str(c) for c in r] for r in data] != TEAM_ANSWERS[team]:
                print(f"::error title={TITLE} {team} query answer differs::{data} != {TEAM_ANSWERS[team]}")
                return 1
        step = "read system.billing.attributed_cost"
        _, chk = w.run(CHECK_SQL)
        whs_n, billed, active, queries, over = (_num(v) for v in chk[0])
        _, teams = w.run(chargeback_sql("system.billing.usage", "system.billing.attributed_cost", SINCE))
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={TITLE}::the workspace refused ({msg[:300]}); the attribution model and "
                  "chargeback SQL were checked locally only")
            return 0
        if step == "read system.billing.attributed_cost" and table_unavailable(msg):
            print(f"::warning title={TITLE}::system.billing.attributed_cost is not readable here ({msg[:300]}); it is "
                  "Beta and admin-only by default. The 3 tagged team queries ran and matched local")
            return 0
        print(f"::error title={TITLE} {step} failed::{msg[:700]}")
        return 1
    if over:
        print(f"::error title={TITLE}::{int(over)} warehouse(s) have more attributed than billed DBUs, against the "
              "documented method")
        return 1
    split = "; ".join(f"{r[0]} {int(_num(r[1]))} queries {_num(r[2]):.3f} active -> {_num(r[3]):.3f} charged DBU"
                      for r in teams) or "no attributed queries in the last 30 days yet (records arrive within ~24 h)"
    share = f"{active / billed:.0%}" if billed else "n/a"
    print(f"::notice title={TITLE}::3 tagged team queries ran and matched local. Last 30 days: {int(whs_n)} SQL "
          f"warehouse(s), {billed:.3f} DBU billed, {active:.3f} attributed to {int(queries)} queries ({share}); "
          f"attributed <= billed holds. Chargeback by team tag: {split}"[:900])
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--databricks":
        raise SystemExit(run_databricks())
    s = summarise()
    top = s["teams"][0]
    (HERE / "result.json").write_text(json.dumps(
        {"engine": "Python model of the documented attribution + DuckDB chargeback.sql (local) / "
                   "system.billing.attributed_cost on a serverless SQL warehouse (cloud)", **s,
         "headline": f"{s['queries']} tagged queries on a {s['billed_dbus']} DBU morning: {s['attributed_dbus']} DBU "
                     f"attributed ({s['attributed_share']:.0%}), idle spread by share; {top['team']} pays "
                     f"{top['charged_dbus']} DBU"}, indent=2) + "\n")
    print(json.dumps(s, indent=1))
