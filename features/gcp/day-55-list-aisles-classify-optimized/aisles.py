"""Day 55 (Google Cloud): route free-text shopping-list lines to store aisles with **AI.CLASSIFY in optimized mode**
(`optimization_mode => 'MINIMIZE_COST'`, GA, BigQuery release note 2026-11-17). In MINIMIZE_COST mode BigQuery
answers most rows with a local, distilled model and sends only the rest to Gemini; MAXIMIZE_QUALITY sends every row
to Gemini. One query runs both modes over the same 40 Thanksgiving shopping-list lines and 8 aisles.

  python aisles.py                  # local: answer key + keyword-lookup baseline; writes result.json
  python aisles.py --sql N          # print the BigQuery SQL for call form N (lines inlined, no table needed)
  python aisles.py --compare OUT N  # check bq's JSON output against the answer key (cloud.sh)

Call forms (cloud.sh tries them in order and names the accepted one; the argument and its two values come from
BigQuery DataFrames' `bbq.ai.classify(optimization_mode=...)`, upper-cased into `optimization_mode => 'MINIMIZE_COST'`;
the (label, description) category form is the one day 47 ran with):
  1. one AI.CLASSIFY column per mode, categories with descriptions
  2. MINIMIZE_COST only, categories with descriptions
  3. MINIMIZE_COST only, plain labels with the aisle definitions in the input

Must hold (else the run fails): 40 rows back, every MINIMIZE_COST answer is one of the 8 aisles or NULL, and at most
4 NULLs. Reported: accuracy of each mode, the lines each got wrong (line:answer), how often the modes agree, and the
keyword baseline. MINIMIZE_COST accuracy under 0.85 is a warning (a finding about the model, not a broken run).
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MIN_ACCURACY = 0.85
MAX_NULLS = 4
AISLES = {  # label -> description (passed to AI.CLASSIFY with the label in forms 1 and 2)
    "produce": "fresh, unprocessed fruit, vegetables and fresh herbs",
    "dairy_eggs": "refrigerated milk, cream, butter, cheese, yogurt and eggs",
    "meat_seafood": "fresh or chilled raw meat, poultry, ham and fish from the meat or seafood counter",
    "bakery": "fresh bread, rolls, pies and cakes baked in the store",
    "frozen": "anything sold frozen, including frozen turkeys, vegetables, seafood, pie crusts and ice cream",
    "pantry": "shelf-stable food: cans, jars, cartons of broth, dry mixes, baking supplies, sugar, spices, snacks",
    "beverages": "drinks: juice, cider, soda, water, coconut water, coffee and tea",
    "household": "non-food items: paper goods, cleaning supplies, foil and bakeware, trash bags, batteries",
}
FORMS = {1: "both modes side by side, labels with descriptions", 2: "MINIMIZE_COST only, labels with descriptions",
         3: "MINIMIZE_COST only, plain labels, definitions in the input"}
# Local baseline: a generic word -> aisle lookup of the kind a list app starts with, fixed before looking at model
# output and NOT tuned to these 40 lines. The first word (left to right) found in the lookup decides the aisle;
# "s"-plurals match their singular. No hit -> pantry.
LOOKUP = {
    "potato": "produce", "apple": "produce", "cranberry": "produce", "cranberries": "produce", "pumpkin": "produce",
    "onion": "produce", "bean": "produce", "sage": "produce", "lettuce": "produce",
    "milk": "dairy_eggs", "cream": "dairy_eggs", "egg": "dairy_eggs", "butter": "dairy_eggs",
    "cheese": "dairy_eggs", "cheddar": "dairy_eggs", "yogurt": "dairy_eggs",
    "turkey": "meat_seafood", "chicken": "meat_seafood", "salmon": "meat_seafood", "shrimp": "meat_seafood",
    "ham": "meat_seafood", "beef": "meat_seafood",
    "bread": "bakery", "roll": "bakery", "pie": "bakery", "loaf": "bakery", "sourdough": "bakery",
    "frozen": "frozen", "ice": "frozen",
    "coffee": "beverages", "juice": "beverages", "cider": "beverages", "water": "beverages", "soda": "beverages",
    "soap": "household", "towel": "household", "foil": "household", "battery": "household",
    "batteries": "household", "bag": "household",
    "sugar": "pantry", "mix": "pantry", "broth": "pantry", "can": "pantry", "jar": "pantry",
}


def lines() -> list[dict]:
    with open(HERE / "data" / "shopping_list.csv", newline="") as f:
        return [{"line_no": int(r["line_no"]), "line": r["line"], "aisle": r["aisle"]} for r in csv.DictReader(f)]


def keyword_aisle(text: str) -> str:
    for w in re.findall(r"[a-z]+", text.lower()):
        for cand in (w, w[:-1] if w.endswith("s") else None):
            if cand and cand in LOOKUP:
                return LOOKUP[cand]
    return "pantry"


def _lit(s: str) -> str:
    """A GoogleSQL string literal (JSON escaping is valid GoogleSQL for these characters)."""
    return json.dumps(s, ensure_ascii=False)


def sql(form: int) -> str:
    if form not in FORMS:
        raise ValueError(form)
    rows = ",\n    ".join(f"STRUCT({r['line_no']} AS line_no, {_lit(r['line'])} AS line)" for r in lines())
    if form == 3:
        defs = "Store aisles: " + "; ".join(f"{k}: {v}" for k, v in AISLES.items()) + ". "
        cats = "[" + ", ".join(_lit(k) for k in AISLES) + "]"
        text = f"CONCAT({_lit(defs)}, 'Grocery shopping-list line: ', line)"
    else:
        cats = "[" + ", ".join(f"({_lit(k)}, {_lit(v)})" for k, v in AISLES.items()) + "]"
        text = "CONCAT('Grocery shopping-list line: ', line)"
    quality = ("NULL" if form != 1 else
               f"AI.CLASSIFY({text}, categories => {cats}, optimization_mode => 'MAXIMIZE_QUALITY')")
    return f"""-- Day 55: shopping-list lines to aisles with AI.CLASSIFY in optimized mode (optimization_mode, GA 2026-11-17),
-- call form {form} ({FORMS[form]}).
SELECT line_no,
       AI.CLASSIFY({text}, categories => {cats}, optimization_mode => 'MINIMIZE_COST') AS cost,
       {quality} AS quality
FROM UNNEST([
    {rows}
])
ORDER BY line_no
"""


# ---------- cloud output
def _redact(text: str) -> str:
    return re.sub(r"\d{6,}", "<number>", text.replace(os.environ.get("GCP_PROJECT_ID") or "\0", "<project>"))


def _label(v):
    """None stays None; a STRING must be one of the aisles (whitespace/case tolerated); anything else is invalid."""
    if v is None:
        return None
    if isinstance(v, str) and v.strip().lower() in AISLES:
        return v.strip().lower()
    raise ValueError(str(v)[:40])


def score(pred: dict[int, str | None]) -> dict:
    key = {r["line_no"]: r["aisle"] for r in lines()}
    right = sum(1 for n, k in key.items() if pred.get(n) == k)
    return {"accuracy": round(right / len(key), 3), "correct": right,
            "nulls": sum(1 for n in key if pred.get(n) is None),
            "wrong": [f"{n}:{pred[n]}" for n, k in sorted(key.items()) if pred.get(n) is not None and pred[n] != k]}


def check(rows: list[dict], form: int) -> tuple[list[str], dict, dict]:
    key = {r["line_no"] for r in lines()}
    problems, cost, quality = [], {}, {}
    for r in rows:
        try:
            n = int(r.get("line_no"))
            cost[n] = _label(r.get("cost"))
            quality[n] = _label(r.get("quality")) if form == 1 else None
        except (TypeError, ValueError) as e:
            problems.append(f"line {_redact(str(r.get('line_no')))[:20]}: not an aisle ({_redact(str(e))[:60]})")
    if sorted(cost) != sorted(key):
        problems.append(f"{len(cost)} lines back, expected {len(key)}")
    nulls = sum(1 for n in key if cost.get(n) is None)
    if nulls > MAX_NULLS:
        problems.append(f"MINIMIZE_COST returned NULL for {nulls} lines (more than {MAX_NULLS})")
    return problems, cost, quality


def read_rows(path: str) -> list[dict] | None:
    text = Path(path).read_text()
    dec = json.JSONDecoder()
    for i in (k for k, ch in enumerate(text) if ch == "["):
        try:
            obj, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, list) and all(isinstance(r, dict) for r in obj):
            return obj
    return None


def compare(out_path: str, form: int) -> int:
    rows = read_rows(out_path)
    if rows is None:
        print(f"::error title=Unreadable BigQuery output::{_redact(Path(out_path).read_text()[:300])!r}")
        return 1
    problems, cost, quality = check(rows, form)
    if problems:
        print("::error title=Google Cloud day 55 output check failed::" + "; ".join(problems)[:900])
        return 1
    c = score(cost)
    base = local_summary()["keyword_baseline"]
    msg = (f"AI.CLASSIFY optimization_mode => 'MINIMIZE_COST' put 40 shopping-list lines in 8 aisles (form {form}: "
           f"{FORMS[form]}): {c['correct']}/40 right (accuracy {c['accuracy']}), {c['nulls']} NULL; "
           f"wrong: {', '.join(c['wrong']) or 'none'}.")
    if form == 1:
        q = score(quality)
        agree = sum(1 for n in cost if cost[n] is not None and cost[n] == quality.get(n))
        msg += (f" MAXIMIZE_QUALITY: {q['correct']}/40 (accuracy {q['accuracy']}), {q['nulls']} NULL; "
                f"wrong: {', '.join(q['wrong']) or 'none'}. The two modes agree on {agree}/40.")
    msg += f" Keyword lookup: {base['correct']}/40."
    print(f"::notice title=Google Cloud day 55::{msg[:1000]}")
    if c["accuracy"] < MIN_ACCURACY:
        print(f"::warning title=Google Cloud day 55::MINIMIZE_COST accuracy {c['accuracy']} is under {MIN_ACCURACY}")
    return 0


def local_summary() -> dict:
    rows = lines()
    base = score({r["line_no"]: keyword_aisle(r["line"]) for r in rows})
    per_aisle = {a: sum(1 for r in rows if r["aisle"] == a) for a in AISLES}
    return {"lines": len(rows), "aisles": len(AISLES), "lines_per_aisle": per_aisle, "keyword_baseline": base,
            "min_accuracy": MIN_ACCURACY, "queries": 1, "forms": FORMS}


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--local"
    if mode == "--sql":
        print(sql(int(sys.argv[2]) if len(sys.argv) > 2 else 1))
    elif mode == "--compare":
        raise SystemExit(compare(sys.argv[2], int(sys.argv[3])))
    else:
        s = local_summary()
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "answer key + keyword lookup (local) / AI.CLASSIFY optimization_mode MINIMIZE_COST vs "
                       "MAXIMIZE_QUALITY (cloud)", **s}, indent=2) + "\n")
        print(json.dumps(s, indent=2))
