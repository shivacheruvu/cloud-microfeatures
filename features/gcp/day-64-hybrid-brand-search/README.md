# Day 64 · Google Cloud · "Brand + what I want" product search with hybrid VECTOR_SEARCH

**New platform feature:** **hybrid search in `VECTOR_SEARCH`**, **Preview**, per the
[BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes) on **2026-06-25**: `VECTOR_SEARCH`
can combine semantic search with lexical (keyword) search (temporarily disabled on 2026-07-09, restored on
2026-08-03). A single search becomes hybrid when it is given `lexical_search_columns` (an array of `STRING` columns of
the base table) and `lexical_search_query_value` (the keyword query). The
[search functions reference](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/search_functions)
says the lexical columns don't have to be the column the embeddings came from, and that hybrid search works only for
a single search, not batch queries. Day 57 tried `AI.SEARCH(..., mode => 'HYBRID')` as a side comparison over shared
words; this day uses `VECTOR_SEARCH`'s own lexical arguments on a column the embedding never saw.

## What it does
Four store brands (Hollowbrook, Marlowe, Pinecrest, Tidewell; all made up) each sell one yogurt, one coffee, one bread
and one pasta sauce: 16 products. Each product's embedding comes from its name and description only
(`AI.EMBED(..., model => 'embeddinggemma-300m')`, built in, day 53); the brand is its own column. A shopper types a
brand plus a need, for example **Pinecrest** + "bread for school sandwiches". Eight such queries, each brand twice:

```sql
SELECT base.sku, distance
FROM VECTOR_SEARCH(
    TABLE mf_day64_x.products, 'embedding',
    query_value => [/* embedding of "bread for school sandwiches" */],
    lexical_search_columns => ['brand'],
    lexical_search_query_value => 'Pinecrest',
    top_k => 2, distance_type => 'COSINE')
```

The same call without the two lexical arguments is the semantic-only baseline. An embedding finds the right aisle,
but a made-up brand name means nothing to it, so which brand comes first is luck: the brand's product lands in a top 2
for about half the queries. Hybrid search should find it every time.

## Why it matters
Shoppers search by brand, size and product code as much as by meaning. Pure embedding search blurs those exact words;
pure keyword search ignores meaning. Hybrid search in `VECTOR_SEARCH` does both in one call, and the keyword part can
look at a different column (brand, SKU, allergen tags) than the one that was embedded, with no extra index needed.

## How to run
```bash
python features/gcp/day-64-hybrid-brand-search/brand_search.py                       # local answer key, result.json
python features/gcp/day-64-hybrid-brand-search/brand_search.py --sql setup DATASET   # the CREATE TABLE + AI.EMBED SQL
pytest -q tests/test_day64_gcp_hybrid_vector_search.py
```
Embeddings can't run locally, so the local run builds the catalog (a Latin square: each brand once per aisle, never in
the embedded text) and the answer key twice, in pure Python and in DuckDB, which must agree. `cloud.sh` (GitHub
Actions, keyless) creates a short-lived dataset, builds the products table with embeddings, embeds the 8 shopper
phrases, runs the 16 searches in one query and checks them. It **fails** if a search returns the wrong number of rows
or an unknown SKU, an embedding is empty, or hybrid search finds the brand's product for none of the 8 queries (the
lexical part had no effect). Fewer than 8 is a warning. The dataset is deleted on exit (tables expire after an hour).

## Cost
Three on-demand queries on 16 rows (10 MiB minimum each, capped at 20 MiB billed) and 24 short embeddings with the
built-in model, billed as BigQuery compute: a fraction of a cent per run, inside the free trial.

## Result
Local: 16 products, 8 queries, 0 brand words in the embedded text; a keyword match alone gives 4 candidates (one per
aisle) and an aisle match alone gives 4 (one per brand); only both together give the answer.

**Cloud, first run (2026-12-07, merge of PR #197): passed.** 16 searches (8 semantic, 8 hybrid) in one query, 4 s;
every result row in the right aisle, every row with a distance.

| Search | Brand's product in top 2 | Brand's product first (by distance) |
|---|---|---|
| Chance (2 of 4 brands per aisle) | 4 of 8 | 2 of 8 |
| `VECTOR_SEARCH`, semantic only | 6 of 8 | 2 of 8 |
| **`VECTOR_SEARCH`, hybrid** (`lexical_search_columns => ['brand']`) | **8 of 8** | **8 of 8** |

The embedding found the aisle every time but picked the brand no better than chance for the first slot; adding the
brand as a lexical query on a column the embedding never saw put the right product first for all eight queries, in
the same call and with no index. Hybrid rows still carry the semantic distance, so the second slot is the nearest
product of another brand in the same aisle.
