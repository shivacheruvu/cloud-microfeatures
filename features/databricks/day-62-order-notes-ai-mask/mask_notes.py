"""Day 62 (Databricks): mask customer details in grocery delivery notes with **ai_mask version 2.0** (Beta, Databricks
platform release notes, 2026-11-23): "takes a list of system-defined classifiers and masks sensitive data with a
Databricks-built detection model", opted into with `options => map('version', '2.0')`. It returns a VARIANT
(`response`, `metadata.version`, `error_message`) and replaces each value with its classifier in brackets, numbered
when a row has several distinct values of one classifier (`[NAME_1]`, `[NAME_2]`); version 1.0 wrote `[MASKED]`.

The story: the fulfilment vendor gets the delivery notes customers type at checkout ("Call Maria Lopez at
312-555-0147 if the oat milk is out"). The vendor needs the instructions, not the customer. One SQL call per note:

  ai_mask(note, array('NAME', 'EMAIL_ADDRESS', 'PHONE_NUMBER', 'STREET_ADDRESS'), options => map('version', '2.0'))

data/order_notes.json holds 12 synthetic notes (fictional names, 555 numbers, example.com addresses), each with its
hand-labelled values and the grocery words that must survive. The local reference masker applies the documented
placeholder rules to those labels and produces the expected text; a regex guard (emails and phone numbers) is the
safety net the pipeline runs on the masked text before release.

  python mask_notes.py                # local: reference masks + guard, writes result.json
  python mask_notes.py --sql          # print the Databricks SQL
  python mask_notes.py --databricks   # serverless SQL warehouse via the Statement Execution API (cloud.sh)

Must hold in the cloud (else the run fails): 12 rows, each a non-null response with no error_message and
metadata.version 2.0. Reported (a difference is a warning, a finding about the model): labelled values that leak, notes
the regex guard would hold back, grocery words lost, and exact matches with the reference text.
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
CLASSIFIERS = ("NAME", "EMAIL_ADDRESS", "PHONE_NUMBER", "STREET_ADDRESS")
GUARD = {"EMAIL_ADDRESS": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
         "PHONE_NUMBER": re.compile(r"\b\d{3}[-. ]\d{3}[-. ]\d{4}\b")}
TITLE = "Databricks day 62"


def notes() -> list[dict]:
    return json.loads((HERE / "data" / "order_notes.json").read_text())


def reference_mask(note: str, pii: list[list[str]]) -> str:
    """ai_mask 2.0's documented placeholders applied to the hand-labelled values: [CLASSIFIER], or [CLASSIFIER_n] by
    first appearance when a row has several distinct values of one classifier; identical text reuses its placeholder."""
    by_cls: dict[str, list[str]] = {}
    for cls, value in sorted(pii, key=lambda p: note.index(p[1])):
        if value not in by_cls.setdefault(cls, []):
            by_cls[cls].append(value)
    tag = {}
    for cls, values in by_cls.items():
        for i, v in enumerate(values, 1):
            tag[v] = f"[{cls}]" if len(values) == 1 else f"[{cls}_{i}]"
    for v in sorted(tag, key=len, reverse=True):
        note = note.replace(v, tag[v])
    return note


def guard_hits(text: str) -> list[str]:
    return [m for rx in GUARD.values() for m in rx.findall(text or "")]


def leaks(n: dict, masked: str | None) -> list[str]:
    low = (masked or "").lower()
    return [v for _, v in n["pii"] if v.lower() in low]


def lost_words(n: dict, masked: str | None) -> list[str]:
    return [w for w in n["keep"] if w not in (masked or "")]


def _lit(s: str) -> str:
    """A Databricks SQL string literal. Backslashes and quotes are refused rather than escaped."""
    if "\\" in s or "'" in s:
        raise ValueError("backslash or quote in a SQL literal")
    return "'" + s + "'"


def sql() -> str:
    rows = ",\n    ".join(f"({n['id']}, {_lit(n['note'])})" for n in notes())
    classes = ", ".join(_lit(c) for c in CLASSIFIERS)
    return f"""-- Day 62: delivery notes for the fulfilment vendor, customer details masked with ai_mask version 2.0 (Beta)
SELECT id, to_json(ai_mask(note, array({classes}), options => map('version', '2.0'))) AS masked
FROM VALUES
    {rows}
  AS t(id, note)
ORDER BY id"""


def parse(rows: list[list]) -> dict[int, dict | None]:
    out = {}
    for r in rows:
        try:
            out[int(r[0])] = json.loads(r[1]) if r[1] else None
        except (TypeError, ValueError, IndexError):
            continue
    return out


def check(got: dict[int, dict | None]) -> list[str]:
    problems = []
    want = [n["id"] for n in notes()]
    if sorted(got) != want:
        problems.append(f"rows back {sorted(got)}, expected {want}")
    for i in want:
        if i not in got:
            continue
        d = got[i]
        if not isinstance(d, dict) or d.get("error_message") or not isinstance(d.get("response"), str):
            problems.append(f"{i}: no response, error {str((d or {}).get('error_message'))[:160]}")
            continue
        if str((d.get("metadata") or {}).get("version")) != "2.0":
            problems.append(f"{i}: metadata.version {(d.get('metadata') or {}).get('version')!r}, expected 2.0")
    return problems


def score(got: dict[int, dict | None]) -> dict:
    out = {"notes": 0, "values_labelled": 0, "values_leaked": 0, "leaked_in": [], "guard_held_back": [],
           "grocery_words_lost": {}, "exact_matches": 0, "placeholders": 0}
    for n in notes():
        m = (got.get(n["id"]) or {}).get("response")
        out["notes"] += 1
        out["values_labelled"] += len(n["pii"])
        lk = leaks(n, m)
        out["values_leaked"] += len(lk)
        if lk:
            out["leaked_in"].append(n["id"])
        if guard_hits(m):
            out["guard_held_back"].append(n["id"])
        lost = lost_words(n, m)
        if lost:
            out["grocery_words_lost"][str(n["id"])] = lost
        out["exact_matches"] += m == reference_mask(n["note"], n["pii"])
        out["placeholders"] += len(re.findall(r"\[[A-Z_]+?(?:_\d+)?\]", m or ""))
    return out


# ---------- Databricks SQL (Statement Execution API)
def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@(?!example\.)[\w-]+\.[\w.]+", "<user>", text)
    return re.sub(r"\b\d{7,}\b", "<id>", text)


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


def statement(wh: str, text: str) -> list[list]:
    res = _api("POST", "/api/2.0/sql/statements",
               {"warehouse_id": wh, "statement": text, "wait_timeout": "50s", "on_wait_timeout": "CONTINUE"})
    for _ in range(84):  # up to ~7 more minutes: warehouse start plus model inference
        if res["status"]["state"] not in ("PENDING", "RUNNING"):
            break
        time.sleep(5)
        res = _api("GET", f"/api/2.0/sql/statements/{res['statement_id']}")
    if res["status"]["state"] != "SUCCEEDED":
        msg = res["status"].get("error", {}).get("message", "")
        raise RuntimeError(f"{res['status']['state']}: {msg[:450]}".replace("\n", " "))
    return res.get("result", {}).get("data_array", []) or []


def compute_refused(text: str) -> bool:
    t = text.lower()
    return ("feature_disabled" in t or "not active" in t or "cancelled" in t
            or "could not be processed by the warehouse" in t)


def preview_off(text: str) -> bool:
    t = text.lower()
    return "ai_mask" in t and ("version" in t or "preview" in t or "not enabled" in t or "unresolved_routine" in t
                               or "not supported" in t)


def run_databricks() -> int:
    try:
        whs = _api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={TITLE}::no SQL warehouse in the workspace")
            return 1
        wh = next((w for w in whs if w.get("enable_serverless_compute")), whs[0])["id"]
        got = parse(statement(wh, sql()))
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={TITLE}::the workspace refused ({msg[:300]}); the reference masks and guard were "
                  "checked locally only")
            return 0
        if preview_off(msg):
            print(f"::warning title={TITLE}::ai_mask version 2.0 is not available ({msg[:300]}); it is Beta and a "
                  "workspace admin must turn it on on the Previews page. Checked locally only")
            return 0
        print(f"::error title={TITLE} failed::{msg[:700]}")
        return 1
    problems = check(got)
    if problems:
        print(f"::error title={TITLE} check failed::{_redact('; '.join(problems))[:800]}")
        return 1
    s = score(got)
    print(f"::notice title={TITLE}::ai_mask 2.0 masked {s['notes']} delivery notes with {s['placeholders']} "
          f"placeholders: {s['values_labelled'] - s['values_leaked']}/{s['values_labelled']} labelled customer values "
          f"masked, {s['notes'] - len(s['guard_held_back'])}/{s['notes']} notes pass the email/phone guard, "
          f"{s['exact_matches']}/{s['notes']} equal to the reference text, grocery words lost in "
          f"{len(s['grocery_words_lost'])} notes")
    if s["leaked_in"] or s["guard_held_back"] or s["grocery_words_lost"]:
        print(f"::warning title={TITLE}::model findings: leaks in notes {s['leaked_in']}, guard holds back "
              f"{s['guard_held_back']}, grocery words lost {json.dumps(s['grocery_words_lost'])}")
    return 0


def summarise() -> dict:
    ns = notes()
    masked = {n["id"]: reference_mask(n["note"], n["pii"]) for n in ns}
    cls = [c for n in ns for c, _ in n["pii"]]
    return {"notes": len(ns), "classifiers": list(CLASSIFIERS),
            "values_labelled": len(cls), "by_classifier": {c: cls.count(c) for c in CLASSIFIERS},
            "notes_without_pii": sum(not n["pii"] for n in ns),
            "guard_hits_raw": sum(bool(guard_hits(n["note"])) for n in ns),
            "guard_hits_masked": sum(bool(guard_hits(m)) for m in masked.values()),
            "reference_leaks": sum(len(leaks(n, masked[n["id"]])) for n in ns),
            "grocery_words_kept": sum(len(n["keep"]) - len(lost_words(n, masked[n["id"]])) for n in ns),
            "grocery_words": sum(len(n["keep"]) for n in ns),
            "numbered_placeholders": sorted({t for m in masked.values() for t in re.findall(r"\[[A-Z_]+_\d+\]", m)}),
            "example": {"note": ns[0]["note"], "masked": masked[ns[0]["id"]]}}


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--local"
    if mode == "--sql":
        print(sql())
    elif mode == "--databricks":
        raise SystemExit(run_databricks())
    else:
        s = summarise()
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "reference masker + regex guard (local) / ai_mask version 2.0 on a serverless SQL warehouse "
                       "(cloud)", **s}, indent=2) + "\n")
        print(json.dumps(s, indent=2))
