"""Day 60 Google Cloud: a Databricks SQL query translated to GoogleSQL by the BigQuery Migration Service
(Databricks and Spark SQL translation, Preview, 2026-11-24), then run in BigQuery and checked against a local reference.

Local (no credentials):  python translate_check.py            -> computes the expected KPIs, writes result.json
Cloud steps (cloud.sh):  --translate OUT.json                 -> create a translation workflow, poll it, delete it
                         --extract WF.json DIR DATASET        -> DIR/ddl.sql + DIR/query.sql, retargeted to DATASET
                         --insert DATASET                     -> GoogleSQL INSERT of the fixture rows
                         --compare BQ.json WF.json            -> row-by-row check, results as ::notice / ::error
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE_SQL = HERE / "basket_kpis.databricks.sql"
DATA = HERE / "data" / "scans.json"
API = "https://bigquerymigration.googleapis.com/v2"
LOCATION = "us"
# The Databricks SQL translation page lists both task types for the API ("Translation_SparkSQL2BQ or
# SparkSQL2BigQuery_Translation"); the first one the API accepts is used.
TASK_TYPES = ("SparkSQL2BigQuery_Translation", "Translation_SparkSQL2BQ")
REL_PATH = "basket_kpis.sql"
COLUMNS = ("store_id", "basket_id", "scan_ts", "sku", "qty", "unit_price", "promo_discount", "is_void")
KEYS = ("store_id", "sales_month")
INTS = ("baskets", "items", "promo_lines", "distinct_skus")
MONEY = ("net_sales", "avg_basket")
CENT = Decimal("0.01")


def load() -> list[dict]:
    return json.loads(DATA.read_text())["scans"]


def source_sql() -> str:
    return SOURCE_SQL.read_text()


# ---------------------------------------------------------------- local reference (Databricks semantics)
def expected(rows: list[dict]) -> list[dict]:
    groups: dict[tuple, dict] = defaultdict(lambda: {"baskets": set(), "items": 0, "net": Decimal(0),
                                                     "promo_lines": 0, "skus": set()})
    for r in rows:
        if r["is_void"]:
            continue
        g = groups[(r["store_id"], r["scan_ts"][:7])]
        g["baskets"].add(r["basket_id"])
        g["items"] += r["qty"]
        promo = Decimal(str(r["promo_discount"])) if r["promo_discount"] is not None else Decimal(0)
        g["net"] += r["qty"] * Decimal(str(r["unit_price"])) - promo
        g["promo_lines"] += r["promo_discount"] is not None
        g["skus"].add(r["sku"])
    out = []
    for (store, month), g in sorted(groups.items()):
        n = len(g["baskets"])
        out.append({"store_id": store, "sales_month": month, "baskets": n, "items": g["items"],
                    "net_sales": g["net"].quantize(CENT, ROUND_HALF_UP),
                    "avg_basket": (g["net"] / n).quantize(CENT, ROUND_HALF_UP),
                    "promo_lines": g["promo_lines"], "distinct_skus": len(g["skus"])})
    return out


def summarise_local(rows: list[dict]) -> dict:
    exp = expected(rows)
    top = max(exp, key=lambda e: e["avg_basket"])
    return {
        "engine": "Python reference (Databricks SQL semantics) / BigQuery Migration Service SparkSQL->GoogleSQL + BigQuery (cloud)",
        "scan_lines": len(rows),
        "void_lines": sum(r["is_void"] for r in rows),
        "promo_lines": sum(e["promo_lines"] for e in exp),
        "kpi_rows": len(exp),
        "net_sales_total": str(sum(e["net_sales"] for e in exp)),
        "top_avg_basket": f"{top['store_id']} {top['sales_month']} {top['avg_basket']}",
        "headline": f"Databricks SQL basket KPIs: {len(exp)} store-month rows expected; the cloud run translates the "
                    f"query to GoogleSQL with the Migration Service and must return the same rows",
    }


# ---------------------------------------------------------------- translation workflow (REST)
def workflow_body(task_type: str, sql: str) -> dict:
    return {
        "displayName": "cloud-microfeatures-day60",
        "tasks": {
            "basket-kpis": {
                "type": task_type,
                "translationDetails": {
                    "sourceTargetMapping": [{"sourceSpec": {"literal": {"relativePath": REL_PATH,
                                                                         "literalString": sql}}}],
                    "targetReturnLiterals": [f"sql/{REL_PATH}"],
                },
            }
        },
    }


def _call(method: str, url: str, token: str, project: str, body: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                          "x-goog-user-project": project})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": {"message": raw.decode(errors="replace")[:500]}}


def redact(text: str) -> str:
    project = os.environ.get("GCP_PROJECT_ID", "")
    if project:
        text = text.replace(project, "<project>")
    return re.sub(r"[0-9]{6,}", "<number>", text.replace("\n", " "))[-900:]


def translate(out_path: str) -> int:
    project, token = os.environ["GCP_PROJECT_ID"], os.environ["ACCESS_TOKEN"]
    parent = f"{API}/projects/{project}/locations/{LOCATION}/workflows"
    sql = source_sql()
    wf, used = None, None
    for task_type in TASK_TYPES:
        for attempt in range(4):  # the API can take a minute to accept calls after it is first enabled
            code, resp = _call("POST", parent, token, project, workflow_body(task_type, sql))
            if code == 403 and attempt < 3 and re.search(r"not been used|disabled|SERVICE_DISABLED", json.dumps(resp)):
                print(f"::warning title=Migration API not ready::retrying in 30s (HTTP {code})")
                time.sleep(30)
                continue
            break
        if code == 200 and resp.get("name"):
            wf, used = resp, task_type
            break
        print(f"::warning title=Translation task type {task_type} refused::HTTP {code} "
              f"{redact(json.dumps(resp.get('error', resp)))}")
    if wf is None:
        print("::error title=Could not create a SparkSQL translation workflow::see the warnings above")
        return 1
    name = wf["name"]
    try:
        for _ in range(60):
            if wf.get("state") in ("COMPLETED", "FAILED"):
                break
            time.sleep(5)
            code, wf = _call("GET", f"{API}/{name}", token, project)
            if code != 200:
                print(f"::error title=Polling the translation failed::HTTP {code} {redact(json.dumps(wf))}")
                return 1
        wf["_task_type"] = used
        Path(out_path).write_text(json.dumps(wf))
        if wf.get("state") != "COMPLETED":
            print(f"::error title=Translation did not complete::state {wf.get('state')}")
            return 1
        return 0
    finally:  # nothing is kept: the workflow is deleted whatever happened
        code, resp = _call("DELETE", f"{API}/{name}", token, project)
        if code != 200:
            print(f"::warning title=Could not delete the translation workflow::HTTP {code}")


# ---------------------------------------------------------------- reading the translation
def translated_literal(wf: dict) -> tuple[str, list[dict]]:
    for task in wf.get("tasks", {}).values():
        res = task.get("taskResult", {}).get("translationTaskResult", {})
        lits = res.get("translatedLiterals", [])
        logs = res.get("reportLogMessages", [])
        for lit in lits:
            if lit.get("relativePath", "").endswith(REL_PATH):
                return lit.get("literalString", ""), logs
    raise ValueError("no translated literal for " + REL_PATH)


def strip_comments(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--")).strip()


def split_statements(sql: str) -> list[str]:
    out, cur, quote = [], [], None
    for ch in sql:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch == ";":
            s = "".join(cur).strip()
            if s:
                out.append(s)
            cur = []
            continue
        cur.append(ch)
    s = "".join(cur).strip()
    if s:
        out.append(s)
    return out


TABLE_REF = re.compile(r"`[^`\s]*\bgrocery\.scans`|(?:`?[\w-]+`?\.)?`?grocery`?\.`?scans`?", re.I)


def retarget(sql: str, dataset: str) -> str:
    """Point grocery.scans at the run's short-lived dataset (`project.dataset.scans`)."""
    return TABLE_REF.sub(f"`{dataset}.scans`", sql)


def split_translation(literal: str) -> tuple[str, str]:
    stmts = split_statements(strip_comments(literal))
    ddl = [s for s in stmts if re.match(r"CREATE\s", s, re.I)]
    query = [s for s in stmts if re.match(r"(SELECT|WITH)\b", s, re.I)]
    if len(ddl) != 1 or len(query) != 1:
        raise ValueError(f"expected 1 CREATE and 1 SELECT, got {len(ddl)} and {len(query)} of {len(stmts)}")
    return ddl[0], query[0]


def mapped_functions(query: str) -> list[str]:
    found = []
    for pat, label in [(r"FORMAT_TIMESTAMP", "date_format -> FORMAT_TIMESTAMP"),
                       (r"FORMAT_DATETIME", "date_format -> FORMAT_DATETIME"),
                       (r"COALESCE", "nvl -> COALESCE"), (r"IFNULL", "nvl -> IFNULL"),
                       (r"\bIF\s*\(", "if -> IF"), (r"\bCASE\b", "if -> CASE"),
                       (r"ARRAY_LENGTH", "size -> ARRAY_LENGTH"), (r"ARRAY_AGG\s*\(\s*DISTINCT", "collect_set -> ARRAY_AGG(DISTINCT)"),
                       (r"SAFE_DIVIDE", "/ -> SAFE_DIVIDE"), (r"ROUND", "round -> ROUND")]:
        if re.search(pat, query, re.I):
            found.append(label)
    return found


def insert_sql(dataset: str, rows: list[dict]) -> str:
    def lit(v):
        if v is None:
            return "NULL"
        if isinstance(v, bool):
            return "TRUE" if v else "FALSE"
        if isinstance(v, int):
            return str(v)
        if isinstance(v, float):
            return f"NUMERIC '{v:.2f}'"
        return "'" + str(v).replace("'", "") + "'"
    values = ",\n".join("(" + ", ".join(lit(r[c]) for c in COLUMNS) + ")" for r in rows)
    return f"INSERT INTO `{dataset}.scans` ({', '.join(COLUMNS)}) VALUES\n{values};\n"


# ---------------------------------------------------------------- checking BigQuery's rows
def compare(bq_rows: list[dict], exp: list[dict]) -> list[str]:
    problems = []
    got = {(r.get("store_id"), r.get("sales_month")): r for r in bq_rows}
    want = {(e["store_id"], e["sales_month"]): e for e in exp}
    if set(got) != set(want):
        problems.append(f"keys differ: missing {sorted(set(want) - set(got))}, extra {sorted(set(got) - set(want))}")
    for k in sorted(set(got) & set(want)):
        g, e = got[k], want[k]
        for c in INTS:
            if g.get(c) is None or int(g[c]) != e[c]:
                problems.append(f"{k} {c}: {g.get(c)} != {e[c]}")
        for c in MONEY:
            if g.get(c) is None or abs(Decimal(str(g[c])) - e[c]) > Decimal("0.0051"):
                problems.append(f"{k} {c}: {g.get(c)} != {e[c]}")
    order = [(r.get("store_id"), r.get("sales_month")) for r in bq_rows]
    if order != sorted(order):
        problems.append("rows are not ordered by store_id, sales_month")
    return problems


def check(bq_path: str, wf_path: str) -> int:
    exp = expected(load())
    bq_rows = json.loads(Path(bq_path).read_text() or "[]")
    problems = compare(bq_rows, exp)
    wf = json.loads(Path(wf_path).read_text())
    literal, logs = translated_literal(wf)
    _, query = split_translation(literal)
    if problems:
        print(f"::error title=Translated query differs from Databricks semantics::{len(problems)} problems: "
              + redact("; ".join(problems[:6])))
        print(f"::notice title=Google Cloud day 60 translated query::{redact(query)}")
        return 1
    errs = sum(1 for m in logs if str(m.get("severity", "")).upper() == "ERROR")
    print(f"::notice title=Google Cloud day 60 (SparkSQL -> GoogleSQL)::Migration Service ({wf.get('_task_type')}) "
          f"translated the Databricks DDL + query; BigQuery returned all {len(exp)} store-month KPI rows equal to the "
          f"Databricks-semantics reference; translator log messages: {len(logs)} ({errs} errors); mapped: "
          + ", ".join(mapped_functions(query)))
    print(f"::notice title=Google Cloud day 60 translated query::{redact(query)}")
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        res = summarise_local(load())
        (HERE / "result.json").write_text(json.dumps(res, indent=2) + "\n")
        for e in expected(load()):
            print({k: str(v) for k, v in e.items()})
        print(res["headline"])
        return 0
    cmd = argv[0]
    if cmd == "--translate":
        return translate(argv[1])
    if cmd == "--extract":
        wf = json.loads(Path(argv[1]).read_text())
        literal, _ = translated_literal(wf)
        if "ERROR_TYPE" in literal:
            print("::error title=Translation contains ERROR_TYPE::a type could not be mapped")
            return 1
        ddl, query = split_translation(literal)
        out = Path(argv[2])
        (out / "ddl.sql").write_text(retarget(ddl, argv[3]) + ";\n")
        (out / "query.sql").write_text(retarget(query, argv[3]) + ";\n")
        return 0
    if cmd == "--insert":
        sys.stdout.write(insert_sql(argv[1], load()))
        return 0
    if cmd == "--compare":
        return check(argv[1], argv[2])
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
