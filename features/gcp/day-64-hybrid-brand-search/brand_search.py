"""Day 64 (Google Cloud): "<brand> + what I want" product search with **hybrid VECTOR_SEARCH** in BigQuery
(Preview, BigQuery release notes 2026-06-25: VECTOR_SEARCH "can now perform hybrid search, which combines semantic
search with lexical search").

Sixteen products: four store brands (Hollowbrook, Marlowe, Pinecrest, Tidewell) each make one yogurt, one coffee,
one bread and one pasta sauce. The embedding is built from the product name and description only; the brand sits in
its own column. A shopper types a brand and a need ("Pinecrest" + "bread for school sandwiches"):

* semantic only: VECTOR_SEARCH on the embedding finds the right aisle, but a made-up brand name means nothing to an
  embedding model, so which of the four brands comes first is luck (2 of 4 in a top 2);
* hybrid: the same call plus `lexical_search_columns => ['brand']` and `lexical_search_query_value => 'Pinecrest'`
  should put Pinecrest's bread first. The lexical part searches a different column from the embedding, which the
  reference page says is allowed.

  python brand_search.py                          # local: answer key from a DuckDB and a pure-Python reference
  python brand_search.py --sql setup DATASET      # CREATE TABLE with AI.EMBED (embeddinggemma-300m) embeddings
  python brand_search.py --sql qemb DATASET       # embed the 8 shopper phrases with the same model
  python brand_search.py --search DATASET QEMB    # 16 VECTOR_SEARCH calls (8 semantic, 8 hybrid), top_k 2
  python brand_search.py --check SEARCH_JSON      # annotations for cloud.sh

Fails the cloud run if: a search returns the wrong number of rows or an unknown SKU, an embedding is empty, or the
hybrid search finds the branded product for none of the 8 queries (the lexical part had no effect). Fewer than 8
is a warning; the semantic-only numbers are reported for comparison.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODEL = "embeddinggemma-300m"
TOP_K = 2
BRANDS = ("Hollowbrook", "Marlowe", "Pinecrest", "Tidewell")

# category -> four (name, description) items; brand i makes item (i + offset) so each brand makes one per category
CATEGORIES = {
    "YG": ("yogurt", [
        ("Plain Greek yogurt 32 oz", "Thick strained whole-milk yogurt, high in protein, plain and unsweetened."),
        ("Vanilla skyr 5.3 oz", "Icelandic-style cultured dairy, very thick, lightly sweetened with vanilla."),
        ("Strawberry low-fat yogurt 6 oz", "Smooth low-fat yogurt with strawberry fruit on the bottom."),
        ("Coconut milk yogurt 5.3 oz", "Dairy-free cultured coconut yogurt with live cultures."),
    ]),
    "CF": ("coffee", [
        ("Medium roast ground coffee 12 oz", "Balanced ground coffee for drip machines and pour-over."),
        ("Dark roast whole bean coffee 2 lb", "Bold whole coffee beans to grind at home for espresso or French press."),
        ("Decaf ground coffee 10 oz", "Swiss-water decaffeinated ground coffee, medium body."),
        ("Cold brew coffee concentrate 32 oz", "Ready-to-pour coffee concentrate, mix one to one with water or milk."),
    ]),
    "BR": ("bread", [
        ("Whole wheat sandwich bread 20 oz", "Soft sliced whole wheat loaf for sandwiches and toast."),
        ("White sandwich bread 20 oz", "Classic soft sliced white bread for sandwiches."),
        ("Sourdough round 24 oz", "Crusty naturally leavened sourdough loaf, unsliced."),
        ("Multigrain seeded loaf 22 oz", "Sliced bread with oats, flax and sunflower seeds."),
    ]),
    "PS": ("pasta sauce", [
        ("Marinara pasta sauce 24 oz", "Tomato sauce with garlic and oregano for spaghetti."),
        ("Tomato basil pasta sauce 24 oz", "Slow-simmered tomatoes with fresh basil for pasta."),
        ("Vodka cream pasta sauce 24 oz", "Creamy tomato sauce with a splash of vodka for penne."),
        ("Roasted garlic pasta sauce 24 oz", "Tomato pasta sauce with roasted garlic and onion."),
    ]),
}

# (qid, category, brand, what the shopper typed besides the brand); two brands per category, every brand twice
QUERIES = [
    ("q1", "YG", "Hollowbrook", "yogurt to eat with granola at breakfast"),
    ("q2", "YG", "Tidewell", "a cup of yogurt for a lunchbox"),
    ("q3", "CF", "Marlowe", "coffee for my morning brew"),
    ("q4", "CF", "Pinecrest", "coffee to make at home"),
    ("q5", "BR", "Pinecrest", "bread for school sandwiches"),
    ("q6", "BR", "Hollowbrook", "a loaf of bread"),
    ("q7", "PS", "Tidewell", "sauce for spaghetti night"),
    ("q8", "PS", "Marlowe", "jar of pasta sauce"),
]


def products() -> list[dict]:
    out = []
    for c, (cat, (_, items)) in enumerate(CATEGORIES.items()):
        for b, brand in enumerate(BRANDS):
            name, desc = items[(b + c) % 4]          # a Latin square: each brand gets a different item per aisle
            out.append({"sku": f"{cat}-{b + 1}", "category": cat, "brand": brand, "name": name,
                        "description": desc})
    return out


# ---------- local references: the answer key two ways
def tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def reference() -> dict[str, str]:
    """Pure Python: the product in the query's aisle whose brand column contains the query's brand token."""
    out = {}
    for qid, cat, brand, _ in QUERIES:
        hits = [p["sku"] for p in products() if p["category"] == cat and tokens(brand) <= tokens(p["brand"])]
        if len(hits) != 1:
            raise ValueError(f"{qid}: {len(hits)} products match")
        out[qid] = hits[0]
    return out


def duckdb_answer_key() -> dict[str, str]:
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE products (sku VARCHAR, category VARCHAR, brand VARCHAR, name VARCHAR, description VARCHAR)")
    con.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?)",
                    [(p["sku"], p["category"], p["brand"], p["name"], p["description"]) for p in products()])
    con.execute("CREATE TABLE queries (qid VARCHAR, category VARCHAR, brand VARCHAR, need VARCHAR)")
    con.executemany("INSERT INTO queries VALUES (?, ?, ?, ?)", QUERIES)
    rows = con.execute("""
        SELECT q.qid, p.sku FROM queries q JOIN products p
          ON p.category = q.category AND lower(p.brand) = lower(q.brand)
        ORDER BY q.qid""").fetchall()
    return dict(rows)


def run_local() -> dict:
    key = reference()
    if duckdb_answer_key() != key:
        raise SystemExit("DuckDB and Python answer keys disagree")
    prods = {p["sku"]: p for p in products()}
    brand_in_text = sum(q[2].lower() in (p["name"] + " " + p["description"]).lower() for q in QUERIES
                        for p in prods.values())
    return {
        "engine": "pure Python + DuckDB answer key (local) / AI.EMBED (embeddinggemma-300m) + VECTOR_SEARCH, "
                  "semantic and hybrid (cloud)",
        "products": len(prods), "brands": len(BRANDS), "aisles": len(CATEGORIES), "queries": len(QUERIES),
        "top_k": TOP_K,
        "brand_words_in_embedded_text": brand_in_text,
        "lexical_only_matches_per_query": len(CATEGORIES),
        "aisle_only_matches_per_query": len(BRANDS),
        "semantic_only_expected_by_chance": f"{TOP_K}/{len(BRANDS)} of queries",
        "answer_key": {qid: {"brand": b, "need": need, "sku": key[qid], "product": prods[key[qid]]["name"]}
                       for qid, _, b, need in QUERIES},
    }


# ---------- BigQuery SQL
def _q(s: str) -> str:
    if "'" in s or "\\" in s:
        raise ValueError("literals must not contain quotes or backslashes")
    return "'" + s + "'"


def _ds(ds: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", ds):
        raise ValueError("bad dataset name")
    return ds


def sql_setup(ds: str) -> str:
    rows = ",\n    ".join(
        f"STRUCT({_q(p['sku'])} AS sku, {_q(p['category'])} AS category, {_q(p['brand'])} AS brand, "
        f"{_q(p['name'])} AS name, {_q(p['description'])} AS description)" for p in products())
    return f"""-- Day 64 Google Cloud: 16 products, embedding from name + description only (the brand is its own column)
CREATE OR REPLACE TABLE {_ds(ds)}.products AS
SELECT p.*, AI.EMBED(CONCAT(p.name, '. ', p.description), model => '{MODEL}').result AS embedding
FROM UNNEST([
    {rows}
]) AS p
"""


def sql_qemb(ds: str) -> str:
    rows = ",\n    ".join(f"STRUCT({_q(qid)} AS qid, {_q(need)} AS need)" for qid, _, _, need in QUERIES)
    return f"""-- Day 64 Google Cloud: embed the shopper phrases (without the brand) with the same model
SELECT q.qid, AI.EMBED(q.need, model => '{MODEL}').result AS e,
  (SELECT COUNTIF(IFNULL(ARRAY_LENGTH(embedding), 0) = 0) FROM {_ds(ds)}.products) AS empty_products,
  (SELECT COUNT(*) FROM {_ds(ds)}.products) AS n_products
FROM UNNEST([
    {rows}
]) AS q
ORDER BY q.qid
"""


def _vec(e: list) -> str:
    vals = [float(x) for x in e]
    if not vals:
        raise ValueError("empty query embedding")
    return "[" + ",".join(f"{v:.8g}" for v in vals) + "]"


def sql_search(ds: str, qemb: dict[str, list]) -> str:
    parts = []
    for qid, _, brand, _ in QUERIES:
        vec = _vec(qemb[qid])
        for mode in ("semantic", "hybrid"):
            lexical = (f",\n    lexical_search_columns => ['brand'],\n    lexical_search_query_value => {_q(brand)}"
                       if mode == "hybrid" else "")
            parts.append(f"""SELECT {_q(qid)} AS qid, {_q(mode)} AS mode, base.sku AS sku, distance
FROM VECTOR_SEARCH(
    TABLE {_ds(ds)}.products, 'embedding',
    query_value => {vec}{lexical},
    top_k => {TOP_K}, distance_type => 'COSINE')""")
    return ("-- Day 64 Google Cloud: semantic vs hybrid VECTOR_SEARCH, one single search per query and mode\n"
            + "\nUNION ALL\n".join(parts) + "\nORDER BY qid, mode, distance\n")


# ---------- reading bq output and checking it
def read_bq_json(text: str) -> list[dict]:
    """bq may print a --scopes warning before the JSON array."""
    if text.lstrip().startswith("["):
        return json.loads(text)
    i = text.find("\n[")
    return json.loads(text[i + 1:]) if i >= 0 else []


def query_embeddings(rows: list[dict]) -> tuple[dict[str, list], list[str]]:
    errors = []
    emb = {r["qid"]: r.get("e") or [] for r in rows}
    if sorted(emb) != sorted(q[0] for q in QUERIES):
        errors.append(f"query embeddings for {sorted(emb)}")
    if any(not v for v in emb.values()):
        errors.append("a shopper phrase got an empty embedding")
    if rows and (int(rows[0].get("n_products") or 0) != 16 or int(rows[0].get("empty_products") or 0)):
        errors.append(f"products table: {rows[0].get('n_products')} rows, {rows[0].get('empty_products')} without "
                      "an embedding")
    dims = {len(v) for v in emb.values() if v}
    if len(dims) > 1:
        errors.append(f"embedding sizes {sorted(dims)}")
    return emb, errors


def check(rows: list[dict]) -> tuple[list[str], list[str], dict]:
    key = reference()
    cat = {p["sku"]: p["category"] for p in products()}
    qcat = {q[0]: q[1] for q in QUERIES}
    errors, warnings = [], []
    ranked: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        if r.get("sku") not in cat:
            errors.append(f"unknown sku {r.get('sku')!r} for {r.get('qid')}/{r.get('mode')}")
            continue
        ranked.setdefault((r["qid"], r["mode"]), []).append(r)
    for qid, *_ in QUERIES:
        for mode in ("semantic", "hybrid"):
            n = len(ranked.get((qid, mode), []))
            if n != TOP_K:
                errors.append(f"{qid}/{mode}: {n} rows, expected {TOP_K}")

    def order(rs):  # rows without a semantic distance (lexical-only hits) are listed after the scored ones
        return [r["sku"] for r in sorted(rs, key=lambda r: (r.get("distance") is None,
                                                            float(r["distance"]) if r.get("distance") is not None
                                                            else 0.0))]
    s = {"top_k": TOP_K, "queries": len(QUERIES)}
    for mode in ("semantic", "hybrid"):
        lists = {qid: order(ranked.get((qid, mode), [])) for qid, *_ in QUERIES}
        s[f"{mode}_brand_in_top{TOP_K}"] = sum(key[q] in lists[q] for q in lists)
        s[f"{mode}_brand_first_by_distance"] = sum(bool(lists[q]) and lists[q][0] == key[q] for q in lists)
        s[f"{mode}_rows_in_right_aisle"] = sum(cat[sku] == qcat[q] for q in lists for sku in lists[q])
        s[f"{mode}_rows_without_distance"] = sum(r.get("distance") is None for (q, m), rs in ranked.items()
                                                 if m == mode for r in rs)
    s["hybrid_missed"] = sorted(q for q, *_ in QUERIES
                                if key[q] not in [r["sku"] for r in ranked.get((q, "hybrid"), [])])
    if not errors:
        if s["hybrid_brand_in_top2"] == 0:
            errors.append("hybrid search found the branded product for none of the queries: the lexical part had "
                          "no effect")
        elif s["hybrid_brand_in_top2"] < len(QUERIES):
            warnings.append(f"hybrid search found the branded product for {s['hybrid_brand_in_top2']} of "
                            f"{len(QUERIES)} queries (missed {s['hybrid_missed']})")
        if s["semantic_rows_in_right_aisle"] < len(QUERIES) * TOP_K // 2:
            warnings.append(f"semantic search kept only {s['semantic_rows_in_right_aisle']} of "
                            f"{len(QUERIES) * TOP_K} results in the right aisle")
    return errors, warnings, s


def headline(s: dict) -> str:
    return (f"brand + need over 16 products: hybrid VECTOR_SEARCH had the brand's product in the top {TOP_K} for "
            f"{s['hybrid_brand_in_top2']}/{s['queries']} queries, semantic only {s['semantic_brand_in_top2']}/"
            f"{s['queries']} (chance: {s['queries'] * TOP_K // len(BRANDS)})")


def main(argv: list[str]) -> int:
    if argv[:1] == ["--sql"]:
        print({"setup": sql_setup, "qemb": sql_qemb}[argv[1]](argv[2]), end="")
        return 0
    if argv[:1] == ["--search"]:
        emb, errors = query_embeddings(read_bq_json(Path(argv[2]).read_text()))
        if errors:
            for e in errors:
                print(f"::error title=Day 64 embeddings::{e}", file=sys.stderr)
            return 1
        print(sql_search(argv[1], emb), end="")
        return 0
    if argv[:1] == ["--check"]:
        errors, warnings, s = check(read_bq_json(Path(argv[1]).read_text()))
        for e in errors:
            print(f"::error title=Day 64 hybrid search::{e}")
        for w in warnings:
            print(f"::warning title=Day 64 hybrid search::{w}")
        if not errors:
            print(f"::notice title=Google Cloud day 64::{headline(s)}")
        print(f"::notice title=Google Cloud day 64 detail::" + json.dumps(s, separators=(",", ":")))
        return 1 if errors else 0
    res = run_local()
    (HERE / "result.json").write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
