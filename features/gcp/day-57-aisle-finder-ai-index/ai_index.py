"""Day 57 (Google Cloud): an aisle finder with no embedding column at all, using a BigQuery **AI index**
(`CREATE AI INDEX`, Preview, release note 2026-11-19). The index is built and kept current by BigQuery: it embeds the
indexed text itself, and `AI.SEARCH(TABLE products, 'shopper words', top_k => 3)` searches it with no column name, no
model and no embedding anywhere in the table.

Day 44 searched the same 12 products with an autonomously generated embedding column (a GENERATED ... AI.EMBED column
that the table carries); day 46 added a reranker. This day removes the embedding column: the table holds only
sku/name/aisle/description.

  python ai_index.py                          # local: answer key + word-overlap baseline, writes result.json
  python ai_index.py --sql setup DATASET      # CREATE TABLE + the first 11 products
  python ai_index.py --sql index DATASET      # CREATE AI INDEX on description (form 1)
  python ai_index.py --sql index_auto DATASET # CREATE AI INDEX ... (AUTO COLUMNS) (form 2, if form 1 is refused)
  python ai_index.py --sql status DATASET     # INFORMATION_SCHEMA.AI_INDEXES coverage, polled by cloud.sh
  python ai_index.py --sql fresh DATASET      # INSERT the late product (oat milk) once the index is built
  python ai_index.py --sql probe DATASET      # AI.SEARCH for the late product's query only, polled after the insert
  python ai_index.py --sql search DATASET     # AI.SEARCH for every shopper query, top 3 each
  python ai_index.py --sql search_hybrid DATASET   # same with mode => 'HYBRID' (Preview; warning-only comparison)
  python ai_index.py --status status.json ROWS     # exit 0 at 100% coverage of ROWS rows, 2 while building
  python ai_index.py --probe probe.json      # exit 0 once the late product is searchable, 2 while not yet
  python ai_index.py --compare search.json [hybrid.json]   # cloud.sh: check the result against the answer key

Must hold: the index reaches 100% coverage; after the oat milk is inserted the index picks it up with nothing done by
hand. The first cloud run (2026-11-30) showed AI_INDEXES reporting 100% three seconds after the insert with an unchanged
byte count, while search did not return the new row yet, so cloud.sh now also polls the search itself (probe) until
the late product shows up, and reports how long that took; every query returns hits; at least MIN_CORRECT of the 9 queries put the expected product first; the
late oat milk is in the top 3 for "dairy-free milk for my coffee".
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MIN_CORRECT = 6     # day 44's vector search got 6-7/9 on these queries
TOP_K = 3

PRODUCTS = [  # sku, name, aisle, description (same catalog as days 44-46)
    ("HF-1001", "Whole milk", "Dairy", "Fresh pasteurized cow's milk, 4% fat, one gallon jug"),
    ("HF-2002", "Salted butter", "Dairy", "Churned sweet cream with sea salt, four quarter-pound sticks for baking"),
    ("HF-3001", "Large eggs", "Dairy", "A dozen grade A large brown eggs from cage-free hens"),
    ("PR-4001", "Bananas", "Produce", "Ripe yellow bananas sold by the bunch, a potassium-rich snack"),
    ("PR-4002", "Baby spinach", "Produce", "Washed tender baby spinach leaves in a clamshell"),
    ("BK-5001", "Sourdough loaf", "Bakery", "Crusty naturally leavened sourdough baked in store each morning"),
    ("PN-6001", "Rolled oats", "Pantry", "Old-fashioned whole grain rolled oats for porridge"),
    ("PN-6002", "Spaghetti", "Pantry", "Durum wheat semolina spaghetti, one pound box"),
    ("PN-6003", "Marinara sauce", "Pantry", "Tomato basil marinara in a glass jar"),
    ("HH-7001", "Dish soap", "Household", "Lemon scented liquid soap that cuts grease on pots and pans"),
    ("FZ-8001", "Vanilla ice cream", "Frozen", "Vanilla bean ice cream, one and a half quart tub"),
]
FRESH = ("DA-1005", "Oat milk", "Dairy", "Plant-based oat drink, barista style, foams for lattes")

QUERIES = [  # qid, what a shopper types, the product that should come first
    ("q1", "hot cereal for breakfast", "PN-6001"),
    ("q2", "something to wash the dishes after dinner", "HH-7001"),
    ("q3", "leafy greens for a salad", "PR-4002"),
    ("q4", "cold sweet dessert", "FZ-8001"),
    ("q5", "fruit for a lunchbox", "PR-4001"),
    ("q6", "pasta sauce", "PN-6003"),
    ("q7", "fresh bread", "BK-5001"),
    ("q8", "ingredients for an omelette", "HF-3001"),
    ("q9", "dairy-free milk for my coffee", "DA-1005"),   # only findable once the index has picked up the late row
]
FRESH_QID = "q9"


# ---------- local baseline: plain word overlap, what a LIKE / keyword search would find
def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9'-]+", text.lower())) - {"a", "an", "for", "the", "my", "to", "of", "in", "on",
                                                            "and", "after", "one", "each", "from", "that"}


def lexical_top(query: str, catalog: list[tuple]) -> str | None:
    best, score = None, 0
    for sku, name, _, desc in catalog:
        s = len(_words(query) & _words(f"{name} {desc}"))
        if s > score:
            best, score = sku, s
    return best


def summarise() -> dict:
    catalog = PRODUCTS + [FRESH]
    names = {p[0]: p[1] for p in catalog}
    lex = {qid: lexical_top(q, catalog) for qid, q, _ in QUERIES}
    return {
        "products_initial": len(PRODUCTS),
        "products_total": len(catalog),
        "embedding_columns_in_table": 0,
        "queries": len(QUERIES),
        "top_k": TOP_K,
        "min_correct": MIN_CORRECT,
        "answer_key": {qid: {"query": q, "sku": sku, "product": names[sku]} for qid, q, sku in QUERIES},
        "lexical_correct": sum(lex[qid] == sku for qid, _, sku in QUERIES),
        "baselines": {
            "day44_generated_embedding_column": {"engine": "AI.SEARCH over a GENERATED AI.EMBED column "
                                                           "(embeddinggemma-300m)", "correct": "6-7/9"},
            "day46_rerank": {"engine": "AI.SEARCH over the same column with rerank => TRUE", "correct": "9/9"},
        },
    }


# ---------- BigQuery SQL
def _ds(ds: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", ds):
        raise ValueError(f"bad dataset name {ds!r}")
    return ds


def _q(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _values(rows: list[tuple]) -> str:
    return ",\n  ".join("(" + ", ".join(_q(v) for v in r) + ")" for r in rows)


SETUP_SQL = """-- Day 57: a plain product table; no embedding column anywhere
CREATE TABLE `{ds}.products` (sku STRING, name STRING, aisle STRING, description STRING);
INSERT INTO `{ds}.products` (sku, name, aisle, description) VALUES
  {rows};
"""
INDEX_SQL = """-- Day 57: BigQuery builds and maintains the embeddings inside the index
CREATE AI INDEX products_idx ON `{ds}.products`({cols});
"""
STATUS_SQL = """-- Day 57: index build progress
SELECT
  i.index_name,
  i.index_status.index_state AS index_state,
  i.coverage_percentage,
  i.unindexed_row_count,
  i.total_logical_bytes,
  (SELECT COUNT(*) FROM `{ds}.products`) AS table_rows
FROM `{ds}`.INFORMATION_SCHEMA.AI_INDEXES AS i
"""
FRESH_SQL = """-- Day 57: a product arrives after the index is built; nothing else is done
INSERT INTO `{ds}.products` (sku, name, aisle, description) VALUES
  {rows};
"""
SEARCH_SQL = """-- Day 57: shopper words -> products through the AI index (no column, no model, no embedding named)
SELECT qid, sku, distance, rnk FROM (
  SELECT qid, sku, distance, ROW_NUMBER() OVER (PARTITION BY qid ORDER BY distance, sku) AS rnk FROM (
{arms}
  )
) WHERE rnk <= {k}
ORDER BY qid, rnk
"""
SEARCH_ARM = ("    SELECT '{qid}' AS qid, base.sku AS sku, distance "
              "FROM AI.SEARCH(TABLE `{ds}.products`, {text}, top_k => {k}{extra})")
PROBE_SQL = """-- Day 57: is the late product searchable yet?
SELECT base.sku AS sku, distance FROM AI.SEARCH(TABLE `{ds}.products`, {text}, top_k => {k})
"""


def bigquery_sql(part: str, ds: str) -> str:
    ds = _ds(ds)
    if part == "setup":
        return SETUP_SQL.format(ds=ds, rows=_values(PRODUCTS))
    if part == "index":
        return INDEX_SQL.format(ds=ds, cols="description")
    if part == "index_auto":
        return INDEX_SQL.format(ds=ds, cols="AUTO COLUMNS")
    if part == "status":
        return STATUS_SQL.format(ds=ds)
    if part == "fresh":
        return FRESH_SQL.format(ds=ds, rows=_values([FRESH]))
    if part == "probe":
        q = dict((qid, text) for qid, text, _ in QUERIES)[FRESH_QID]
        return PROBE_SQL.format(ds=ds, text=_q(q), k=TOP_K)
    if part in ("search", "search_hybrid"):
        extra = ", mode => 'HYBRID'" if part == "search_hybrid" else ""
        arms = "\n    UNION ALL\n".join(SEARCH_ARM.format(qid=qid, ds=ds, text=_q(q), k=TOP_K, extra=extra)
                                        for qid, q, _ in QUERIES)
        return SEARCH_SQL.format(arms=arms, k=TOP_K)
    raise ValueError(part)


# ---------- cloud output
def _redact(text: str) -> str:
    return re.sub(r"\d{6,}", "<number>", text.replace(os.environ.get("GCP_PROJECT_ID") or "\0", "<project>"))


def read_rows(path: Path) -> list[dict]:
    """bq --format=json output (may start with a warning line) -> list of row dicts."""
    text = path.read_text()
    dec = json.JSONDecoder()
    for i in (k for k, ch in enumerate(text) if ch == "["):
        try:
            obj, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, list) and all(isinstance(r, dict) for r in obj):
            return obj
    print(f"::error title=Unreadable BigQuery output::{path.name}: {_redact(text[:400])!r}")
    raise SystemExit(1)


def check_status(rows: list[dict], expected: int) -> tuple[str, str]:
    """('done' | 'waiting' | 'failed', message) for the AI_INDEXES poll."""
    if len(rows) != 1:
        return ("waiting", "index not listed yet") if not rows else ("failed", f"{len(rows)} indexes listed")
    r = rows[0]
    n = lambda k: int(float(r.get(k) or 0))
    if n("table_rows") != expected:
        return "failed", f"table has {n('table_rows')} rows, expected {expected}"
    state = str(r.get("index_state") or "")
    if "DISABLED" in state.upper():
        return "failed", f"index state {state}"
    cov, left = n("coverage_percentage"), n("unindexed_row_count")
    msg = f"{state or '?'}, coverage {cov}%, {left} unindexed, {n('total_logical_bytes')} bytes"
    return ("done" if cov >= 100 and left == 0 else "waiting"), msg


def evaluate(rows: list[dict]) -> dict:
    by_q: dict[str, list[tuple[int, str]]] = {}
    for r in rows:
        by_q.setdefault(r["qid"], []).append((int(float(r["rnk"])), r["sku"]))
    top = {q: [s for _, s in sorted(v)] for q, v in by_q.items()}
    key = {qid: sku for qid, _, sku in QUERIES}
    errors = []
    missing = sorted(set(key) - set(top))
    if missing:
        errors.append(f"no hits for {missing}")
    correct = [q for q in key if top.get(q, [None])[0] == key[q]]
    errors_prefix = f"{len(correct)}/{len(key)} right"
    if len(correct) < MIN_CORRECT:
        errors.append(f"only {len(correct)}/{len(key)} queries put the expected product first (need {MIN_CORRECT})")
    fresh = top.get(FRESH_QID, [])
    if FRESH[0] not in fresh:
        errors.append(f"the late-arriving {FRESH[1]} is not in the top {TOP_K} for {FRESH_QID}: {fresh}")
    return {"top": top, "correct": len(correct), "wrong": {q: top.get(q, [None])[0] for q in key if q not in correct},
            "fresh_rank": fresh.index(FRESH[0]) + 1 if FRESH[0] in fresh else None,
            "errors": [errors_prefix] + errors if errors else []}


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else "--local"
    if mode == "--sql":
        print(bigquery_sql(argv[1], argv[2] if len(argv) > 2 else "DATASET"))
        return 0
    if mode == "--status":
        state, msg = check_status(read_rows(Path(argv[1])), int(argv[2]))
        print(msg)
        if state == "failed":
            print(f"::error title=Day 57 AI index::{_redact(msg)}")
            return 1
        return 0 if state == "done" else 2
    if mode == "--probe":
        skus = [r.get("sku") for r in read_rows(Path(argv[1]))]
        print(f"top {TOP_K} for {FRESH_QID}: {skus}")
        return 0 if FRESH[0] in skus else 2
    if mode == "--compare":
        e = evaluate(read_rows(Path(argv[1])))
        s = summarise()
        if e["errors"]:
            print(f"::error title=Day 57 AI index search::{_redact('; '.join(e['errors']))[:850]}")
            return 1
        hybrid = ""
        if len(argv) > 2 and Path(argv[2]).exists() and Path(argv[2]).stat().st_size:
            h = evaluate(read_rows(Path(argv[2])))
            hybrid = f"; mode => 'HYBRID': {h['correct']}/{s['queries']}"
        wrong = ", ".join(f"{q} got {sku}" for q, sku in e["wrong"].items()) or "none"
        print(f"::notice title=Google Cloud day 57::AI.SEARCH through a CREATE AI INDEX (no embedding column) put the "
              f"expected product first for {e['correct']}/{s['queries']} shopper queries (word overlap "
              f"{s['lexical_correct']}/{s['queries']}, day 44 generated column 6-7/9){hybrid}; the oat milk inserted "
              f"after the build ranked #{e['fresh_rank']} for '{s['answer_key'][FRESH_QID]['query']}'. Misses: {wrong}")
        print("DAY57_RESULT " + json.dumps({k: e[k] for k in ("correct", "fresh_rank", "wrong")}))
        return 0
    s = summarise()
    (HERE / "result.json").write_text(json.dumps(
        {"engine": "word-overlap baseline + answer key (local) / CREATE AI INDEX + AI.SEARCH (cloud)", **s},
        indent=2) + "\n")
    print(json.dumps(s, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
