"""Day 75 (Google Cloud): out-of-stock substitutes with the **single query syntax of VECTOR_SEARCH** in BigQuery
(GA, BigQuery release notes 2026-12-16: VECTOR_SEARCH "supports a single query syntax for searching a single
vector", which the notes say improves query performance).

Sixteen products are on the shelf and four are out of stock. Every product has a small hand-made "shelf profile"
embedding (dairy, sweet, savory, crunchy, plant-based), so the answer is exact and can be computed locally. For each
out-of-stock item the store wants the 3 nearest in-stock products by cosine distance:

* single form (new): one VECTOR_SEARCH per item, the item's vector passed as `query_value => [...]`;
* batch form (the older way): one VECTOR_SEARCH with `TABLE wanted` as the query table.

Both must return exactly the local answer (same SKUs, same order, distances within 1e-9).

  python substitutes.py                        # local: answer key from pure Python and DuckDB, writes result.json
  python substitutes.py --sql setup DATASET    # CREATE TABLE shelf / wanted
  python substitutes.py --sql single DATASET   # 4 single-form searches in one query
  python substitutes.py --sql batch DATASET    # 1 batch-form search
  python substitutes.py --check SINGLE_JSON BATCH_JSON   # annotations for cloud.sh
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOP_K = 3
DIMS = ("dairy", "sweet", "savory", "crunchy", "plant")
TOL = 1e-9
GOOD = 0.10   # a substitute closer than this (cosine distance) is offered to the shopper

# sku -> (name, profile); all made up
SHELF = {
    "MLK-W": ("Whole milk 1 gal", (0.90, 0.20, 0.00, 0.00, 0.00)),
    "MLK-2": ("2% milk 1 gal", (0.85, 0.20, 0.00, 0.00, 0.05)),
    "SOY-M": ("Soy milk 64 oz", (0.30, 0.25, 0.00, 0.00, 0.90)),
    "ALM-M": ("Almond milk 64 oz", (0.25, 0.35, 0.00, 0.05, 0.95)),
    "GRK-Y": ("Greek yogurt 32 oz", (0.90, 0.10, 0.15, 0.00, 0.00)),
    "COC-Y": ("Coconut yogurt 24 oz", (0.35, 0.40, 0.00, 0.00, 0.80)),
    "CHD-B": ("Sharp cheddar block 8 oz", (0.80, 0.00, 0.60, 0.10, 0.00)),
    "HUM-C": ("Classic hummus 10 oz", (0.00, 0.00, 0.70, 0.00, 0.80)),
    "TRT-C": ("Tortilla chips 13 oz", (0.00, 0.00, 0.60, 0.90, 0.50)),
    "PRZ-T": ("Pretzel twists 16 oz", (0.00, 0.05, 0.70, 0.85, 0.30)),
    "GRN-L": ("Honey almond granola 12 oz", (0.00, 0.60, 0.00, 0.80, 0.60)),
    "OAT-B": ("Oat bars 6 ct", (0.00, 0.70, 0.00, 0.50, 0.60)),
    "DRK-C": ("Dark chocolate bar 3.5 oz", (0.10, 0.80, 0.00, 0.30, 0.40)),
    "BTR-K": ("Butter cookies 12 oz", (0.40, 0.80, 0.00, 0.60, 0.00)),
    "SAL-M": ("Medium salsa 16 oz", (0.00, 0.10, 0.80, 0.00, 0.70)),
    "PNB-C": ("Creamy peanut butter 16 oz", (0.00, 0.30, 0.50, 0.20, 0.70)),
}
WANTED = {
    "OAT-M": ("Oat milk 64 oz", (0.30, 0.30, 0.00, 0.00, 0.90)),
    "POT-C": ("Kettle potato chips 8 oz", (0.00, 0.00, 0.70, 0.90, 0.40)),
    "VAN-I": ("Vanilla ice cream 48 oz", (0.80, 0.90, 0.00, 0.00, 0.00)),
    "CRM-C": ("Cream cheese 8 oz", (0.90, 0.10, 0.40, 0.00, 0.00)),
}


# ---------- local references: the answer key two ways
def cosine_distance(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return 1.0 - dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def reference() -> dict[str, list[tuple[str, float]]]:
    """Pure Python: for each wanted SKU, the TOP_K nearest shelf SKUs by cosine distance."""
    out = {}
    for w, (_, wv) in WANTED.items():
        d = sorted(((s, cosine_distance(wv, sv)) for s, (_, sv) in SHELF.items()), key=lambda t: (t[1], t[0]))
        if d[TOP_K - 1][1] + 1e-6 >= d[TOP_K][1] or any(d[i][1] + 1e-6 >= d[i + 1][1] for i in range(TOP_K - 1)):
            raise ValueError(f"{w}: near-tie in the top {TOP_K}, the answer would not be stable")
        out[w] = d[:TOP_K]
    return out


def duckdb_answer_key() -> dict[str, list[tuple[str, float]]]:
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE shelf (sku VARCHAR, embedding DOUBLE[])")
    con.executemany("INSERT INTO shelf VALUES (?, ?)", [(s, list(v)) for s, (_, v) in SHELF.items()])
    con.execute("CREATE TABLE wanted (sku VARCHAR, embedding DOUBLE[])")
    con.executemany("INSERT INTO wanted VALUES (?, ?)", [(s, list(v)) for s, (_, v) in WANTED.items()])
    rows = con.execute(f"""
        SELECT wanted, sku, distance FROM (
          SELECT w.sku AS wanted, s.sku, list_cosine_distance(w.embedding, s.embedding) AS distance,
                 row_number() OVER (PARTITION BY w.sku ORDER BY list_cosine_distance(w.embedding, s.embedding)) AS rn
          FROM wanted w CROSS JOIN shelf s)
        WHERE rn <= {TOP_K} ORDER BY wanted, distance""").fetchall()
    out: dict[str, list] = {}
    for w, s, d in rows:
        out.setdefault(w, []).append((s, d))
    return out


def same(a: dict, b: dict) -> bool:
    return sorted(a) == sorted(b) and all(
        [s for s, _ in a[w]] == [s for s, _ in b[w]] and
        all(abs(x - y) <= TOL for (_, x), (_, y) in zip(a[w], b[w])) for w in a)


def run_local() -> dict:
    key = reference()
    if not same(duckdb_answer_key(), key):
        raise SystemExit("DuckDB and Python answer keys disagree")
    good = {w: [s for s, d in key[w] if d <= GOOD] for w in key}
    return {
        "engine": "pure Python + DuckDB list_cosine_distance (local) / VECTOR_SEARCH single query syntax and "
                  "batch form, COSINE, brute force (cloud)",
        "shelf_products": len(SHELF), "out_of_stock": len(WANTED), "top_k": TOP_K, "dimensions": len(DIMS),
        "good_substitute_max_distance": GOOD,
        "good_substitutes": sum(len(v) for v in good.values()),
        "items_without_a_good_substitute": sorted(w for w in good if not good[w]),
        "answer_key": {w: {"product": WANTED[w][0],
                           "substitutes": [{"sku": s, "product": SHELF[s][0], "distance": round(d, 6)}
                                           for s, d in key[w]]}
                       for w in sorted(key)},
    }


# ---------- BigQuery SQL
def _ds(ds: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", ds):
        raise ValueError("bad dataset name")
    return ds


def _q(s: str) -> str:
    if "'" in s or "\\" in s:
        raise ValueError("literals must not contain quotes or backslashes")
    return "'" + s + "'"


def _vec(v) -> str:
    return "[" + ", ".join(repr(float(x)) for x in v) + "]"


def _table(ds: str, name: str, items: dict) -> str:
    rows = ",\n    ".join(f"STRUCT({_q(s)} AS sku, {_q(n)} AS name, {_vec(v)} AS embedding)"
                          for s, (n, v) in items.items())
    return f"CREATE OR REPLACE TABLE {_ds(ds)}.{name} AS\nSELECT * FROM UNNEST([\n    {rows}\n]);\n"


def sql_setup(ds: str) -> str:
    return ("-- Day 75 Google Cloud: 16 shelf products and 4 out-of-stock items with shelf-profile embedding\n"
            + _table(ds, "shelf", SHELF) + _table(ds, "wanted", WANTED))


def sql_single(ds: str) -> str:
    parts = [f"""SELECT {_q(w)} AS wanted, base.sku AS sku, distance
FROM VECTOR_SEARCH(
    TABLE {_ds(ds)}.shelf, 'embedding',
    query_value => {_vec(v)},
    top_k => {TOP_K}, distance_type => 'COSINE')""" for w, (_, v) in WANTED.items()]
    return ("-- Day 75 Google Cloud: VECTOR_SEARCH single query syntax, one search per out-of-stock item\n"
            + "\nUNION ALL\n".join(parts) + "\nORDER BY wanted, distance\n")


def sql_batch(ds: str) -> str:
    return f"""-- Day 75 Google Cloud: the same searches in VECTOR_SEARCH's batch form (query table)
SELECT query.sku AS wanted, base.sku AS sku, distance
FROM VECTOR_SEARCH(
    TABLE {_ds(ds)}.shelf, 'embedding',
    TABLE {_ds(ds)}.wanted,
    query_column_to_search => 'embedding',
    top_k => {TOP_K}, distance_type => 'COSINE')
ORDER BY wanted, distance
"""


# ---------- reading bq output and checking it
def read_bq_json(text: str) -> list[dict]:
    """bq may print a --scopes warning before the JSON array."""
    if text.lstrip().startswith("["):
        return json.loads(text)
    i = text.find("\n[")
    return json.loads(text[i + 1:]) if i >= 0 else []


def to_answer(rows: list[dict]) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(r.get("wanted"), []).append((r.get("sku"), float(r["distance"])
                                                    if r.get("distance") is not None else float("nan")))
    return {w: sorted(v, key=lambda t: t[1]) for w, v in out.items()}


def diff(label: str, got: dict, key: dict) -> list[str]:
    errors = []
    for w in key:
        g = got.get(w, [])
        if [s for s, _ in g] != [s for s, _ in key[w]]:
            errors.append(f"{label} {w}: got {[s for s, _ in g]}, expected {[s for s, _ in key[w]]}")
        elif any(not abs(x - y) <= TOL for (_, x), (_, y) in zip(g, key[w])):
            errors.append(f"{label} {w}: distances {[round(x, 9) for _, x in g]} differ from local "
                          f"{[round(y, 9) for _, y in key[w]]}")
    extra = sorted(set(got) - set(key), key=str)
    if extra:
        errors.append(f"{label}: unexpected query keys {extra}")
    return errors


def check(single_rows: list[dict], batch_rows: list[dict]) -> tuple[list[str], dict]:
    key = reference()
    single, batch = to_answer(single_rows), to_answer(batch_rows)
    errors = diff("single", single, key) + diff("batch", batch, key)
    if not errors and not same(single, batch):
        errors.append("single and batch forms disagree")
    s = {"single_rows": len(single_rows), "batch_rows": len(batch_rows),
         "matched_local_single": sum(not diff("single", {w: single.get(w, [])}, {w: key[w]}) for w in key),
         "matched_local_batch": sum(not diff("batch", {w: batch.get(w, [])}, {w: key[w]}) for w in key),
         "max_abs_distance_diff": max((abs(x - y) for w in key for (_, x), (_, y) in zip(single.get(w, []), key[w])
                                       if not math.isnan(x)), default=None)}
    return errors, s


def headline(key: dict) -> str:
    good = {w: [s for s, d in key[w] if d <= GOOD] for w in key}
    none = [WANTED[w][0] for w in sorted(good) if not good[w]]
    return (f"{len(WANTED)} out-of-stock items, top {TOP_K} of {len(SHELF)} shelf products each: "
            f"{sum(len(v) for v in good.values())} substitutes within cosine distance {GOOD}; "
            f"no good substitute for {', '.join(none) or 'none'}")


def main(argv: list[str]) -> int:
    if argv[:1] == ["--sql"]:
        print({"setup": sql_setup, "single": sql_single, "batch": sql_batch}[argv[1]](argv[2]), end="")
        return 0
    if argv[:1] == ["--check"]:
        errors, s = check(read_bq_json(Path(argv[1]).read_text()), read_bq_json(Path(argv[2]).read_text()))
        for e in errors:
            print(f"::error title=Day 75 VECTOR_SEARCH::{e}")
        if not errors:
            print(f"::notice title=Google Cloud day 75::single query syntax and batch form both equal local: "
                  f"{headline(reference())}")
        print("::notice title=Google Cloud day 75 detail::" + json.dumps(s, separators=(",", ":")))
        return 1 if errors else 0
    res = run_local()
    res["headline"] = headline(reference())
    (HERE / "result.json").write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
