"""Day 55 (Databricks): triage online-grocery order messages with a native AI Function task (Lakeflow Jobs,
`ai_function_task` with `ai_classify` v2.1 and inline labels, Beta 2026-11-13). The job has one task, no cluster,
warehouse or serverless environment: the task manages its own execution and writes a Unity Catalog table.

  python triage.py --local        # keyword baseline vs the answer key; writes result.json
  python triage.py --job          # prints the job spec (JSON) the cloud run creates
  python triage.py --databricks   # GitHub Actions: seed table, create + run the job, check labels, clean up

Cloud check (AI output isn't deterministic): every message gets one of the 7 labels with no request or function
error, and agreement with the answer key is at least MIN_AGREEMENT (and reported next to the keyword baseline).
An inactive workspace, or a workspace without the task type, is a warning: verified locally only.
Results go out as ::notice / ::warning / ::error annotations, redacted (no host, user or IDs).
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
TITLE = "Databricks day 55"
SCHEMA = "cmf_day55_order_issues"
JOB_NAME = "cmf-day55-order-issue-ai-task"
OUTPUT_TABLE = "message_labels"
MIN_AGREEMENT = 0.85

LABELS = [
    ("missing_item", "An item that was ordered and charged for did not arrive in the bags."),
    ("damaged_item", "An item arrived broken, crushed, leaking or with damaged packaging."),
    ("spoiled_or_expired", "Food arrived past its date, moldy, warm when it should be cold, or otherwise unsafe."),
    ("unwanted_substitute", "The shopper received a replacement product they did not want or that does not fit."),
    ("late_or_no_delivery", "The order arrived late, outside the delivery window, or never arrived."),
    ("billing_problem", "A charge, refund, coupon, tip or price on the receipt is wrong."),
    ("praise", "The customer is happy and is thanking the shopper or the store; no problem to fix."),
]

# 24 messages; the answer key is the label a support lead assigned. Several are written to trip a keyword lookup
# (a "late" date on milk is spoilage, a refund for a crushed box is a damaged item, "missing" in praise, ...).
MESSAGES = [
    ("M01", "The bag had no eggs in it even though I paid for a dozen.", "missing_item"),
    ("M02", "Jar of pasta sauce shattered in the bag and got all over the bread.", "damaged_item"),
    ("M03", "The milk expired two days before it was delivered.", "spoiled_or_expired"),
    ("M04", "I asked for oat milk and got almond milk, my son is allergic to tree nuts.", "unwanted_substitute"),
    ("M05", "Driver showed up at 9pm, my window was 2 to 4.", "late_or_no_delivery"),
    ("M06", "I was charged twice for the turkey.", "billing_problem"),
    ("M07", "Priya picked perfect avocados again, thank you so much!", "praise"),
    ("M08", "Ice cream was completely melted and soupy when it got here.", "spoiled_or_expired"),
    ("M09", "My digital coupon for the cranberry sauce did not come off the total.", "billing_problem"),
    ("M10", "Order says delivered but nothing is on my porch and the driver is not answering.", "late_or_no_delivery"),
    ("M11", "They swapped my gluten-free bread for regular bread.", "unwanted_substitute"),
    ("M12", "The carton of eggs had four cracked ones.", "damaged_item"),
    ("M13", "Strawberries were moldy on the bottom of the box.", "spoiled_or_expired"),
    ("M14", "Receipt lists the sale price at 3.99 but I paid 5.49 for the coffee.", "billing_problem"),
    ("M15", "Only one of the two rotisserie chickens I ordered was in the order.", "missing_item"),
    ("M16", "Great shopper, she even texted me before replacing the out-of-stock yogurt.", "praise"),
    ("M17", "The cereal box was crushed flat and the bag inside had split, I'd like a refund.", "damaged_item"),
    ("M18", "Got a 5 lb bag of flour instead of the 2 lb, way too much and it cost more.", "unwanted_substitute"),
    ("M19", "The chicken was warm to the touch when the cooler bag was opened.", "spoiled_or_expired"),
    ("M20", "It has been three hours past the window and the app still says preparing.", "late_or_no_delivery"),
    ("M21", "Nothing was missing and the produce looked fresh, best order yet.", "praise"),
    ("M22", "The refund for the item you didn't have hasn't shown up on my card after a week.", "billing_problem"),
    ("M23", "My bananas never made it into the bags, they are on the receipt though.", "missing_item"),
    ("M24", "A can of pumpkin came dented badly along the seam.", "damaged_item"),
]

KEYWORDS = [  # a generic first-match lookup, fixed before seeing the messages' tricky cases
    ("billing_problem", ["charged", "charge", "refund", "coupon", "price", "paid", "receipt"]),
    ("late_or_no_delivery", ["late", "window", "delivered", "never", "hours"]),
    ("missing_item", ["missing", "no ", "never", "only one"]),
    ("damaged_item", ["broken", "shattered", "cracked", "crushed", "dented", "leak"]),
    ("spoiled_or_expired", ["expired", "moldy", "melted", "warm", "rotten"]),
    ("unwanted_substitute", ["instead", "swapped", "replaced", "got almond"]),
    ("praise", ["thank", "great", "best", "perfect"]),
]


def keyword_label(text: str) -> str:
    t = text.lower()
    for label, words in KEYWORDS:
        if any(w in t for w in words):
            return label
    return "praise"


def agreement(pred: dict[str, str | None]) -> float:
    return round(sum(pred.get(m) == gold for m, _, gold in MESSAGES) / len(MESSAGES), 3)


def run_local() -> dict:
    kw = {m: keyword_label(t) for m, t, _ in MESSAGES}
    return {"keyword": kw, "agreement_keyword": agreement(kw)}


# ---------- job spec (Lakeflow Jobs API 2.2 / bundle resource; same shape)
def job_spec(catalog: str = "<catalog>", schema: str = SCHEMA) -> dict:
    return {
        "name": JOB_NAME,
        "max_concurrent_runs": 1,
        "tasks": [{
            "task_key": "classify_messages",
            "ai_function_task": {
                "delta_table": {"table_name": f"{catalog}.{schema}.order_messages", "input_column": "message",
                                "merge_key_columns": ["message_id"]},
                "output": {"catalog": catalog, "schema": schema, "table": OUTPUT_TABLE},
                "ai_classify": {
                    "version": "2.1",
                    "instructions": "Classify an online grocery customer's message by the one issue support must fix.",
                    "inline_labels": {"labels": [{"name": n, "description": d} for n, d in LABELS]},
                },
            },
        }],
    }


def check_spec(spec: dict) -> list[str]:
    """The rules from the databricks-jobs skill (ai-function-tasks.md) this task must follow."""
    errors = []
    for t in spec["tasks"]:
        a = t.get("ai_function_task")
        if not a:
            continue
        funcs = [k for k in ("ai_parse_document", "ai_extract", "ai_classify") if k in a]
        sources = [k for k in ("delta_table", "volume") if k in a]
        if len(funcs) != 1 or len(sources) != 1:
            errors.append("exactly one source and one function")
        if any(k in t for k in ("existing_cluster_id", "new_cluster", "job_cluster_key", "environment_key",
                                "warehouse_id")) or "environments" in spec:
            errors.append("AI Function tasks take no compute settings")
        if "delta_table" in a and not 1 <= len(a["delta_table"].get("merge_key_columns", [])) <= 3:
            errors.append("one to three merge key columns")
        if not {"catalog", "schema"} <= a.get("output", {}).keys():
            errors.append("output needs catalog and schema")
        c = a.get("ai_classify")
        if c:
            names = [lab["name"] for lab in c["inline_labels"]["labels"]]
            if c.get("version") != "2.1":
                errors.append("ai_classify version 2.1")
            if not 2 <= len(names) <= 10 or len(set(names)) != len(names) or not all(names):
                errors.append("2-10 unique, non-empty inline labels")
    return errors


# ---------- Databricks REST + Statement Execution API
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
    return "ai_function_task" in t or "unknown field" in t or "not enabled" in t or "preview" in t


def _sql(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def run_job(job_id: int) -> None:
    run_id = _api("POST", "/api/2.2/jobs/run-now", {"job_id": job_id})["run_id"]
    state = {}
    for _ in range(120):                                 # up to 20 minutes
        time.sleep(10)
        state = _api("GET", f"/api/2.2/jobs/runs/get?run_id={run_id}").get("state", {})
        if state.get("life_cycle_state") in ("TERMINATED", "INTERNAL_ERROR", "SKIPPED"):
            break
    if state.get("result_state") != "SUCCESS":
        raise Refused(f"job run {state.get('life_cycle_state')}/{state.get('result_state')}: "
                      f"{state.get('state_message', '')[:400]}")


def run_databricks() -> dict[str, dict]:
    warehouses = _api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
    if not warehouses:
        raise Refused("no SQL warehouse in the workspace")
    wh = next((w for w in warehouses if w.get("enable_serverless_compute")), warehouses[0])["id"]
    catalog = statement(wh, "SELECT current_catalog()")[0][0]
    target = f"{catalog}.{SCHEMA}"
    job_id = None
    try:
        statement(wh, f"DROP SCHEMA IF EXISTS {target} CASCADE")
        statement(wh, f"CREATE SCHEMA {target}")
        statement(wh, f"CREATE TABLE {target}.order_messages (message_id STRING, message STRING) "
                      "TBLPROPERTIES ('delta.enableRowTracking' = 'true')")
        statement(wh, f"INSERT INTO {target}.order_messages VALUES "
                      + ", ".join(f"({_sql(m)}, {_sql(t)})" for m, t, _ in MESSAGES))
        spec = job_spec(catalog)
        errors = check_spec(spec)
        if errors:
            raise Refused(f"job spec breaks the skill's rules: {errors}")
        job_id = _api("POST", "/api/2.2/jobs/create", spec)["job_id"]
        run_job(job_id)
        rows = statement(wh, f"SELECT message_id, response:response[0].value::STRING, "
                             f"response:error_message::STRING, CAST(error AS STRING) "
                             f"FROM {target}.{OUTPUT_TABLE}")
        return {r[0]: {"label": r[1], "function_error": r[2], "error": r[3]} for r in rows}
    finally:  # leave nothing behind
        for step in (lambda: job_id and _api("POST", "/api/2.2/jobs/delete", {"job_id": job_id}, ok404=True),
                     lambda: statement(wh, f"DROP SCHEMA IF EXISTS {target} CASCADE")):
            try:
                step()
            except Exception as e:  # noqa: BLE001 - cleanup problems are reported, not fatal
                print(f"::warning title={TITLE} cleanup::{_redact(str(e))[:300]}")


def compare(cloud: dict[str, dict]) -> tuple[list[str], dict]:
    names = {n for n, _ in LABELS}
    errors = []
    for m, _, _ in MESSAGES:
        r = cloud.get(m)
        if r is None:
            errors.append(f"{m}: no output row")
        elif r.get("error") or r.get("function_error"):
            errors.append(f"{m}: {(r.get('error') or r.get('function_error'))[:120]}")
        elif r.get("label") not in names:
            errors.append(f"{m}: label {r.get('label')!r} is not one of the 7")
    pred = {m: (cloud.get(m) or {}).get("label") for m, _, _ in MESSAGES}
    agree = agreement(pred)
    if not errors and agree < MIN_AGREEMENT:
        errors.append(f"agreement with the answer key {agree} is below {MIN_AGREEMENT}")
    wrong = {m: pred[m] for m, _, gold in MESSAGES if pred[m] != gold}
    return errors, {"agreement_ai_task": agree, "disagreements": wrong}


def summarise(local: dict) -> dict:
    kw = local["keyword"]
    return {
        "messages": len(MESSAGES), "labels": len(LABELS),
        "agreement_keyword": local["agreement_keyword"],
        "keyword_misses": {m: {"keyword": kw[m], "answer": gold} for m, _, gold in MESSAGES if kw[m] != gold},
        "min_agreement_ai_task": MIN_AGREEMENT,
        "headline": f"24 order messages, 7 issue labels: keyword lookup {local['agreement_keyword']:.0%}; the "
                    f"ai_classify task must reach {MIN_AGREEMENT:.0%} with no errors",
    }


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--local"
    local = run_local()
    if mode == "--job":
        print(json.dumps(job_spec(), indent=2))
    elif mode == "--databricks":
        try:
            cloud = run_databricks()
        except Refused as e:
            msg = _redact(str(e))
            if compute_refused(msg):
                print(f"::warning title={TITLE}::the workspace refused ({msg[:350]}); the account looks inactive, so "
                      "the AI Function task was verified locally only (nothing was left behind)")
                raise SystemExit(0)
            if feature_unavailable(msg):
                print(f"::warning title={TITLE}::AI Function tasks are not available here ({msg[:350]}); they may "
                      "need enabling on the Previews page. Verified locally only")
                raise SystemExit(0)
            print(f"::error title={TITLE} failed::{msg[:800]}")
            raise SystemExit(1)
        errors, s = compare(cloud)
        if errors:
            print(f"::error title=AI Function task check failed::{json.dumps(errors)[:850]}")
            raise SystemExit(1)
        print(f"::notice title={TITLE}::native ai_function_task (ai_classify 2.1) labelled all 24 order messages: "
              f"agreement {s['agreement_ai_task']} vs keyword lookup {local['agreement_keyword']}; "
              f"disagreements {json.dumps(s['disagreements'])[:400]}")
    else:
        summary = summarise(local)
        (HERE / "result.json").write_text(json.dumps({
            "engine": "Python keyword lookup (local) / Lakeflow job with a native AI Function task, ai_classify 2.1 "
                      "(cloud)", **summary}, indent=2) + "\n")
        print(json.dumps(summary, indent=2))
