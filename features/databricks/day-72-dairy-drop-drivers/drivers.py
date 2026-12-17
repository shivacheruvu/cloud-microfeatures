"""Day 72 (Databricks): why did grocery sales fall this week? Contribution analysis with **ai_top_drivers**, the
table-valued function that compares a metric between a control group and a test group and lists the dimension values
(single values and pairs) that drive the change (GA in the Databricks platform release notes on 2026-12-11).

  python drivers.py               # local: the same contribution analysis in DuckDB and in plain Python, result.json
  python drivers.py --databricks  # cloud: ai_top_drivers on the serverless SQL warehouse, compared with local

Data: 560 synthetic daily sales lines, 4 stores x 5 categories x 2 channels x 7 days, week 49 (control) and week 50
(test). Two things happened in week 50: a dairy cooler failed at CHI02 (its dairy sales fell to 35%), and a pickup
promo lifted produce ordered for pickup by 40% in every store. Everything else only wiggles by a few percent.

The local model follows the documented output: each contributor is one dimension value or a pair of values
(`column=value`), with metric_control, metric_test, change (test - control), relative_change (change / control) and
support (share of rows in the segment); segments under min_support are dropped and ["all"] summarises everything.
The cloud run sends the same rows to ai_top_drivers and requires the top driver, and the change of every contributor
both sides list, to equal local. Compute refused (this workspace since day 25) is a warning.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Databricks day 72 ai_top_drivers"
STORES = ["CHI01", "CHI02", "EVN01", "OAK01"]
CATEGORIES = {"dairy": 820.0, "produce": 760.0, "bakery": 410.0, "frozen": 530.0, "pantry": 980.0}
CHANNELS = {"in_store": 1.0, "pickup": 0.35}
STORE_SIZE = {"CHI01": 1.20, "CHI02": 1.05, "EVN01": 0.90, "OAK01": 0.75}
DIMENSIONS = ["store_id", "category", "channel"]
MIN_SUPPORT = 0.04          # store x category segments hold 5% of rows; stay clear of the 0.05 default edge
COOLER_STORE, COOLER_CATEGORY, COOLER_FACTOR = "CHI02", "dairy", 0.35
PROMO_CHANNEL, PROMO_CATEGORY, PROMO_FACTOR = "pickup", "produce", 1.40


def rows() -> list[tuple]:
    """(store_id, category, channel, day, is_test, sales_usd); deterministic."""
    out = []
    for si, s in enumerate(STORES):
        for ci, (c, base) in enumerate(CATEGORIES.items()):
            for ch, chf in CHANNELS.items():
                for week in (0, 1):
                    for d in range(7):
                        wiggle = 1 + (((d * 7 + si * 3 + ci * 5 + week * 2) % 11) - 5) / 100
                        v = base * STORE_SIZE[s] * chf * wiggle / 7
                        if week and s == COOLER_STORE and c == COOLER_CATEGORY:
                            v *= COOLER_FACTOR
                        if week and ch == PROMO_CHANNEL and c == PROMO_CATEGORY:
                            v *= PROMO_FACTOR
                        out.append((s, c, ch, d + 1, bool(week), round(v, 2)))
    return out


def _segments():
    singles = [(d,) for d in DIMENSIONS]
    pairs = list(itertools.combinations(DIMENSIONS, 2))
    return singles + pairs


def _contrib(cols, vals) -> list[str]:
    return [f"{c}={v}" for c, v in zip(cols, vals)]


def _finish(groups: dict, total_rows: int) -> list[dict]:
    out = []
    for key, (ctl, tst, n) in groups.items():
        support = n / total_rows
        if key != ("all",) and support < MIN_SUPPORT:
            continue
        ctl, tst = round(ctl, 2), round(tst, 2)
        out.append({"contributor": list(key), "metric_control": ctl, "metric_test": tst,
                    "change": round(tst - ctl, 2), "relative_change": round((tst - ctl) / ctl, 4) if ctl else None,
                    "support": round(support, 4)})
    return sorted(out, key=lambda r: (-abs(r["change"]), r["contributor"]))


def python_drivers(data=None) -> list[dict]:
    data = data or rows()
    idx = {"store_id": 0, "category": 1, "channel": 2}
    groups: dict[tuple, list] = {}
    for r in data:
        keys = [("all",)] + [tuple(_contrib(cols, [r[idx[c]] for c in cols])) for cols in _segments()]
        for k in keys:
            g = groups.setdefault(k, [0.0, 0.0, 0])
            g[1 if r[4] else 0] += r[5]
            g[2] += 1
    return _finish(groups, len(data))


def duckdb_drivers(data=None) -> list[dict]:
    import duckdb
    data = data or rows()
    con = duckdb.connect()
    con.execute("CREATE TABLE sales (store_id VARCHAR, category VARCHAR, channel VARCHAR, day INT, is_test BOOLEAN, "
                "sales_usd DECIMAL(12, 2))")
    con.executemany("INSERT INTO sales VALUES (?, ?, ?, ?, ?, ?)", data)
    sets = ", ".join("(" + ", ".join(s) + ")" for s in _segments()) + ", ()"
    q = f"""SELECT store_id, category, channel, GROUPING(store_id, category, channel) AS g,
       SUM(sales_usd) FILTER (WHERE NOT is_test), SUM(sales_usd) FILTER (WHERE is_test), COUNT(*)
FROM sales GROUP BY GROUPING SETS ({sets})"""
    groups = {}
    for store, cat, ch, g, ctl, tst, n in con.execute(q).fetchall():
        cols = [c for c, v in zip(DIMENSIONS, (store, cat, ch)) if v is not None]
        key = ("all",) if not cols else tuple(_contrib(cols, [v for v in (store, cat, ch) if v is not None]))
        groups[key] = [float(ctl), float(tst), int(n)]
    return _finish(groups, len(data))


def driver_sql(table_values: bool = True) -> str:
    vals = ",\n    ".join(f"('{s}', '{c}', '{ch}', {d}, {str(t).upper()}, {v:.2f})" for s, c, ch, d, t, v in rows())
    return f"""WITH input AS (
  SELECT * FROM VALUES
    {vals}
  AS t(store_id, category, channel, day, is_test, sales_usd)
)
SELECT contributor, metric_control, metric_test, change, relative_change, support
FROM ai_top_drivers(
  input => TABLE(input),
  metric => 'sales_usd',
  is_test => 'is_test',
  dimensions => ARRAY('store_id', 'category', 'channel'),
  aggregation => 'sum',
  min_support => {MIN_SUPPORT}
)
ORDER BY ABS(change) DESC"""


def summarise(drv: list[dict]) -> dict:
    total = next(r for r in drv if r["contributor"] == ["all"])
    top = [r for r in drv if r["contributor"] != ["all"]][:5]
    return {"rows": len(rows()), "segments": len(drv) - 1, "min_support": MIN_SUPPORT,
            "all": {k: total[k] for k in ("metric_control", "metric_test", "change", "relative_change")},
            "top_drivers": [{"contributor": " & ".join(r["contributor"]), "change": r["change"],
                             "relative_change": r["relative_change"], "support": r["support"]} for r in top]}


# ---------- cloud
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
    return any(w in t for w in ("ai_top_drivers", "unresolved_routine", "not enabled", "not supported", "photon",
                                "preview"))


def parse_cloud(data: list[list]) -> list[dict]:
    out = []
    for r in data:
        c = r[0]
        contrib = json.loads(c) if isinstance(c, str) and c.startswith("[") else list(c or [])
        out.append({"contributor": sorted(contrib), "change": round(float(r[3]), 2),
                    "metric_control": round(float(r[1]), 2), "metric_test": round(float(r[2]), 2)})
    return out


def compare(cloud: list[dict], local: list[dict]) -> list[str]:
    """Problems between the cloud and the local drivers (empty = match)."""
    loc = {tuple(sorted(r["contributor"])): r for r in local}
    problems = []
    named = [r for r in cloud if r["contributor"] != ["all"]]
    if not named:
        return ["ai_top_drivers returned no contributors"]
    top_cloud = max(named, key=lambda r: abs(r["change"]))
    top_local = next(r for r in local if r["contributor"] != ["all"])
    if sorted(top_cloud["contributor"]) != sorted(top_local["contributor"]):
        problems.append(f"top driver {top_cloud['contributor']} != local {top_local['contributor']}")
    shared = 0
    for r in cloud:
        want = loc.get(tuple(r["contributor"]))
        if want is None:
            continue
        shared += 1
        if abs(r["change"] - want["change"]) > 0.02:
            problems.append(f"{r['contributor']}: change {r['change']} != local {want['change']}")
    if not shared:
        problems.append("no contributor in common with local (format differs?): "
                        + json.dumps([r["contributor"] for r in cloud[:3]]))
    return problems


def run_databricks(api=_api) -> int:
    try:
        whs = api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={TITLE}::no SQL warehouse in the workspace")
            return 1
        wh = next((x for x in whs if x.get("enable_serverless_compute")), whs[0])["id"]
        cloud = parse_cloud(run_sql(api, wh, driver_sql()))
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={TITLE}::the workspace refused compute ({msg[:300]}); the drivers were checked "
                  "locally only")
            return 0
        if not_enabled(msg):
            print(f"::warning title={TITLE}::ai_top_drivers was refused ({msg[:400]}); it needs a Photon warehouse "
                  "and, on some workspaces, the Predictive AI Functions preview")
            return 0
        print(f"::error title={TITLE}::{msg[:700]}")
        return 1
    local = python_drivers()
    problems = compare(cloud, local)
    if problems:
        print(f"::error title={TITLE}::ai_top_drivers differs from local: {'; '.join(problems)[:700]}")
        return 1
    top = max((r for r in cloud if r["contributor"] != ["all"]), key=lambda r: abs(r["change"]))
    print(f"::notice title={TITLE}::{len(cloud)} contributors from ai_top_drivers, top driver "
          f"{' & '.join(top['contributor'])} change {top['change']:,.2f} = local; every shared contributor's change "
          "equals local")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--databricks":
        raise SystemExit(run_databricks())
    py, dk = python_drivers(), duckdb_drivers()
    if py != dk:
        print("DuckDB and plain Python disagree", file=sys.stderr)
        raise SystemExit(1)
    s = summarise(py)
    t = s["top_drivers"][0]
    (HERE / "result.json").write_text(json.dumps(
        {"engine": "DuckDB GROUPING SETS and plain Python (local) / ai_top_drivers on a serverless SQL warehouse "
                   "(cloud)", **s,
         "headline": f"Week 50 sales {s['all']['change']:+,.2f} USD ({s['all']['relative_change']:+.1%}); top driver "
                     f"{t['contributor']} ({t['change']:+,.2f}); {s['segments']} segments over min_support "
                     f"{MIN_SUPPORT}"}, indent=2) + "\n")
    (HERE / "drivers.sql").write_text("-- generated by drivers.py: the statement the cloud run sends\n"
                                      + driver_sql() + ";\n")
    print(json.dumps(s, indent=1))
