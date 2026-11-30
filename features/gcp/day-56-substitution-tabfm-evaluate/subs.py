"""Day 56 (Google Cloud): will an online-grocery shopper accept the substitute the picker chose? Score TabFM v1.1
(the new default model of BigQuery's zero-shot tabular foundation model, Preview 2026-11-23) on a held-out week with
one AI.EVALUATE query: label_col on a BOOL label means classification metrics, no model to train, store or delete.

  python subs.py --make-data          # writes data/substitutions.csv (deterministic; already committed)
  python subs.py --local              # majority / same-brand rule / pure-Python logistic regression; writes result.json
  python subs.py --sql [MODEL]        # prints the AI.EVALUATE query (default model, or e.g. 'TabFM 1.0')
  python subs.py --compare FILE [FILE10]  # checks the default-model output (and, if given, the TabFM 1.0 output)

Data: 160 past substitutions (the context) and 40 from the next week (held out: their labels are only used by
AI.EVALUATE to score, never as context). accepted ~ Bernoulli(sigmoid(logit)) where the logit rises with a same-brand
swap and falls with a price increase, a size mismatch and an organic-to-conventional swap; category shifts it a bit.
TabFM isn't deterministic, so the cloud check is on properties:
  * errors:   no accuracy metric (or an ai_evaluate_status error); TabFM's accuracy not above the majority baseline
  * warnings: TabFM's accuracy more than 0.10 below the local logistic regression's; the TabFM 1.0 comparison
              query refused or missing
"""
from __future__ import annotations

import csv
import json
import math
import os
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data" / "substitutions.csv"
FEATURES = ["category", "price_change_pct", "same_brand", "size_ratio", "organic_to_conventional"]
LABEL = "accepted"
CATEGORY_SHIFT = {"dairy": 0.3, "produce": -0.4, "pantry": 0.5, "frozen": 0.1, "bakery": -0.2}
CONTEXT, HELD_OUT = 160, 40
WARN_GAP = 0.10


def sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def true_logit(cat: str, price: float, same_brand: bool, size: float, org: bool) -> float:
    return (0.4 + CATEGORY_SHIFT[cat] + 1.8 * same_brand - 0.09 * price
            - 4.0 * abs(math.log(size)) - 1.6 * org)


def make_data() -> list[dict]:
    rng = random.Random(56)
    rows = []
    for i in range(CONTEXT + HELD_OUT):
        cat = list(CATEGORY_SHIFT)[i % 5]
        price = round(rng.uniform(-20, 40), 1)            # substitute's price vs the ordered item, in %
        same_brand = rng.random() < 0.4
        size = round(rng.choice([0.5, 0.75, 1.0, 1.0, 1.0, 1.25, 1.5, 2.0]) * rng.uniform(0.95, 1.05), 2)
        org = rng.random() < 0.2
        accepted = rng.random() < sigmoid(true_logit(cat, price, same_brand, size, org))
        rows.append({"order_line": f"{'W' if i >= CONTEXT else 'H'}{i:03d}",
                     "role": "held_out" if i >= CONTEXT else "context", "category": cat, "price_change_pct": price,
                     "same_brand": same_brand, "size_ratio": size, "organic_to_conventional": org, LABEL: accepted})
    return rows


def load_rows() -> list[dict]:
    with open(DATA, newline="") as f:
        return [{**r, "price_change_pct": float(r["price_change_pct"]), "same_brand": r["same_brand"] == "True",
                 "size_ratio": float(r["size_ratio"]), "organic_to_conventional": r["organic_to_conventional"] == "True",
                 LABEL: r[LABEL] == "True"} for r in csv.DictReader(f)]


def split(rows):
    return [r for r in rows if r["role"] == "context"], [r for r in rows if r["role"] == "held_out"]


# ---------- local baselines
def design(r: dict) -> list[float]:
    return ([1.0] + [1.0 if r["category"] == c else 0.0 for c in list(CATEGORY_SHIFT)[1:]]
            + [r["price_change_pct"] / 10, 1.0 if r["same_brand"] else 0.0, abs(math.log(r["size_ratio"])),
               1.0 if r["organic_to_conventional"] else 0.0])


def fit_logistic(rows: list[dict], steps: int = 4000, lr: float = 0.5, l2: float = 1e-3) -> list[float]:
    x = [design(r) for r in rows]
    y = [1.0 if r[LABEL] else 0.0 for r in rows]
    w = [0.0] * len(x[0])
    n = len(x)
    for _ in range(steps):
        grad = [l2 * wi for wi in w]
        for xi, yi in zip(x, y):
            p = sigmoid(sum(a * b for a, b in zip(w, xi)))
            for j, xij in enumerate(xi):
                grad[j] += (p - yi) * xij / n
        w = [wi - lr * g for wi, g in zip(w, grad)]
    return w


def accuracy(pred: list[bool], rows: list[dict]) -> float:
    return round(sum(p == r[LABEL] for p, r in zip(pred, rows)) / len(rows), 3)


def run_local(rows: list[dict]) -> dict:
    ctx, held = split(rows)
    majority = sum(r[LABEL] for r in ctx) * 2 >= len(ctx)
    w = fit_logistic(ctx)
    logit_pred = [sigmoid(sum(a * b for a, b in zip(w, design(r)))) >= 0.5 for r in held]
    return {
        "context_accept_rate": round(sum(r[LABEL] for r in ctx) / len(ctx), 3),
        "held_out_accept_rate": round(sum(r[LABEL] for r in held) / len(held), 3),
        "majority_label": majority,
        "acc_majority": accuracy([majority] * len(held), held),
        "acc_same_brand_rule": accuracy([r["same_brand"] for r in held], held),
        "acc_logistic": accuracy(logit_pred, held),
        "logistic_pred": logit_pred,
    }


# ---------- BigQuery
def _struct(r: dict) -> str:
    return ("STRUCT(" + ", ".join([
        f"'{r['category']}' AS category", f"{r['price_change_pct']} AS price_change_pct",
        f"{str(r['same_brand']).upper()} AS same_brand", f"{r['size_ratio']} AS size_ratio",
        f"{str(r['organic_to_conventional']).upper()} AS organic_to_conventional",
        f"{str(r[LABEL]).upper()} AS {LABEL}"]) + ")")


def bigquery_sql(rows: list[dict], model: str | None = None) -> str:
    ctx, held = split(rows)
    model_arg = f",\n  model => '{model}'" if model else ""
    return ((HERE / "evaluate.sql").read_text()
            .replace("{context}", ",\n      ".join(_struct(r) for r in ctx))
            .replace("{held_out}", ",\n      ".join(_struct(r) for r in held))
            .replace("{model}", model_arg))


def read_bq(path: str) -> list[dict]:
    text = Path(path).read_text()
    start = text.find("[")  # bq may print a warning line before the JSON
    try:
        return json.loads(text[start:]) if start >= 0 else []
    except Exception as e:  # noqa: BLE001 - any shape surprise is reported, redacted, as an annotation
        raw = text[max(start, 0):max(start, 0) + 500].replace(os.environ.get("GCP_PROJECT_ID") or "\0", "<project>")
        print(f"::error title=Unreadable BigQuery output::{type(e).__name__}: {e}; {raw!r}")
        raise SystemExit(1)


def metrics(cloud: list[dict]) -> dict[str, float]:
    """Numeric metrics from AI.EVALUATE's (single) row; keys lower-cased. Column names aren't documented for
    TabFM classification yet, so anything numeric is kept and accuracy is looked up by name."""
    out = {}
    for row in cloud[:1]:
        for k, v in row.items():
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(f):
                out[k.lower()] = round(f, 3)
    return out


def find_accuracy(m: dict[str, float]) -> float | None:
    for k in ("accuracy", "accuracy_score"):
        if k in m:
            return m[k]
    hits = [v for k, v in m.items() if "accuracy" in k and "balanced" not in k]
    return hits[0] if hits else None


def status_error(cloud: list[dict]) -> str:
    for row in cloud:
        s = row.get("ai_evaluate_status")
        if s:
            return str(s)
    return ""


def compare(cloud: list[dict], rows: list[dict], cloud10: list[dict] | None = None):
    local = run_local(rows)
    errors, warnings = [], []
    if not cloud:
        return ["AI.EVALUATE returned no rows"], warnings, {}
    if status_error(cloud):
        return [f"ai_evaluate_status: {status_error(cloud)[:300]}"], warnings, {}
    m = metrics(cloud)
    acc = find_accuracy(m)
    if acc is None:
        return [f"no accuracy metric; columns {sorted(cloud[0].keys())}"], warnings, {"metrics": m}
    if acc <= local["acc_majority"]:
        errors.append(f"TabFM accuracy {acc} is not above the majority baseline's {local['acc_majority']}")
    if acc < local["acc_logistic"] - WARN_GAP:
        warnings.append(f"TabFM accuracy {acc} vs local logistic regression {local['acc_logistic']}")
    summary = {"accuracy_tabfm_default": acc, "metrics": m}
    if cloud10 is not None:
        acc10 = find_accuracy(metrics(cloud10)) if cloud10 and not status_error(cloud10) else None
        if acc10 is None:
            warnings.append("model => 'TabFM 1.0' comparison returned no accuracy")
        else:
            summary["accuracy_tabfm_1_0"] = acc10
    return errors, warnings, summary


def summarise(rows: list[dict], local: dict) -> dict:
    ctx, held = split(rows)
    return {
        "context_rows": len(ctx), "held_out_rows": len(held),
        "context_accept_rate": local["context_accept_rate"], "held_out_accept_rate": local["held_out_accept_rate"],
        "accuracy": {"majority": local["acc_majority"], "same_brand_rule": local["acc_same_brand_rule"],
                     "logistic_regression": local["acc_logistic"]},
        "headline": f"40 held-out substitutions: logistic regression {local['acc_logistic']:.0%}, same-brand rule "
                    f"{local['acc_same_brand_rule']:.0%}, majority {local['acc_majority']:.0%}; "
                    "TabFM v1.1 via AI.EVALUATE must beat majority",
    }


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--local"
    if mode == "--make-data":
        DATA.parent.mkdir(exist_ok=True)
        with open(DATA, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["order_line", "role", *FEATURES, LABEL])
            w.writeheader()
            w.writerows(make_data())
        raise SystemExit(0)
    rows = load_rows()
    if mode == "--sql":
        print(bigquery_sql(rows, sys.argv[2] if len(sys.argv) > 2 else None))
    elif mode == "--compare":
        cloud = read_bq(sys.argv[2])
        cloud10 = read_bq(sys.argv[3]) if len(sys.argv) > 3 and Path(sys.argv[3]).stat().st_size else (
            [] if len(sys.argv) > 3 else None)
        try:
            errors, warnings, summary = compare(cloud, rows, cloud10)
        except Exception as e:  # report what BigQuery returned (metrics only: no project or account details)
            print(f"::error title=AI.EVALUATE output not understood::{type(e).__name__}: {e}; "
                  f"{len(cloud)} row(s), first: {json.dumps(cloud[:1])[:700]}")
            raise SystemExit(1)
        for w in warnings:
            print(f"::warning title=AI.EVALUATE (TabFM) vs local::{w[:900]}")
        if errors:
            print(f"::error title=AI.EVALUATE (TabFM) check failed::{json.dumps(errors)[:900]}")
            raise SystemExit(1)
        local = run_local(rows)
        extra = (f"; with model => 'TabFM 1.0': {summary['accuracy_tabfm_1_0']}"
                 if "accuracy_tabfm_1_0" in summary else "")
        print(f"::notice title=Google Cloud day 56::AI.EVALUATE with TabFM (default model, v1.1) scored 40 held-out "
              f"substitutions: accuracy {summary['accuracy_tabfm_default']} vs local logistic "
              f"{local['acc_logistic']}, same-brand rule {local['acc_same_brand_rule']}, majority "
              f"{local['acc_majority']}{extra}; metrics {json.dumps(summary['metrics'])[:500]}")
    else:
        local = run_local(rows)
        summary = summarise(rows, local)
        (HERE / "result.json").write_text(json.dumps({
            "engine": "pure-Python logistic regression (local) / BigQuery AI.EVALUATE with TabFM v1.1, zero-shot (cloud)",
            **summary}, indent=2) + "\n")
        print(json.dumps(summary, indent=2))
