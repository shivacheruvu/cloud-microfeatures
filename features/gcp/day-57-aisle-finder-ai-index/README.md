# Day 57 · Google Cloud · Aisle finder on a BigQuery AI index: no embedding column at all

**New platform feature:** **AI indexes in BigQuery** (`CREATE AI INDEX`, Preview, **2026-11-19**): an index that
embeds the indexed text itself and keeps up as rows arrive, searched with `AI.SEARCH(TABLE t, 'query', top_k => k)`
with no column, model or embedding named. From the
[BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes) (November 19, 2026; listed on
earlier days, when no syntax page could be read). Overview: [AI indexes](https://docs.cloud.google.com/bigquery/docs/ai-index-overview).
The statement forms and the `INFORMATION_SCHEMA.AI_INDEXES` columns come from a
[hands-on write-up published today](https://dev.classmethod.jp/articles/bigquery-ai-index-semantic-search/)
(Classmethod DevelopersIO, 2026-11-30), because the docs pages timed out on a permission prompt in the build session.

## What it does
Day 44 searched a 12-product catalog through an embedding column the table itself carried (`GENERATED ALWAYS AS
(AI.EMBED(...))`); day 46 added a reranker. Here the table is plain: `sku, name, aisle, description`.
[`ai_index.py`](ai_index.py) and [`cloud.sh`](cloud.sh):

1. create the table with 11 products and `CREATE AI INDEX products_idx ON products(description)` (falls back to
   `(AUTO COLUMNS)` if a named column is refused);
2. poll `INFORMATION_SCHEMA.AI_INDEXES` until `coverage_percentage` is 100 and nothing is unindexed (the write-up
   found the state says `ACTIVE` while coverage is still 0, so coverage is what counts);
3. insert a late product (oat milk) and poll again until all 12 rows are covered, with nothing done by hand, then poll
   `AI.SEARCH` for "dairy-free milk for my coffee" until the oat milk comes back (see the first run below);
4. `AI.SEARCH(TABLE products, '<shopper words>', top_k => 3)` for day 44's 9 queries, then the same with
   `mode => 'HYBRID'` (Preview) as a warning-only comparison.

**Must hold** (else the run fails): every query returns hits, at least **6/9** put the expected product first (day
44's generated column got 6-7/9), and the late oat milk is in the top 3 for "dairy-free milk for my coffee".
Rerank is left out: it needs the Discovery Engine API, and day 46 already covered it.

## Why it matters
Day 44 needed an embedding column, a model choice and a status check per row. With an AI index, the table stays as
the business wrote it and BigQuery owns the embeddings. That is the shortest path from a product table to search
that understands "hot cereal for breakfast" means rolled oats. The write-up notes the limits: a table with an AI index
can't be cloned, copied or renamed, and it can't also have an autonomous-embedding column.

## How to run
```bash
python features/gcp/day-57-aisle-finder-ai-index/ai_index.py          # answer key + word-overlap baseline, result.json
python features/gcp/day-57-aisle-finder-ai-index/ai_index.py --sql index DATASET
pytest -q tests/test_day57_gcp_ai_index.py                              # no credentials needed
bash features/gcp/day-57-aisle-finder-ai-index/cloud.sh                 # GitHub Actions: GCP_PROJECT_ID
```

## Cost
A short-lived US dataset with one 12-row table, deleted on exit (with its index, which bills storage while it exists:
about 18 MB for 3,000 rows in the write-up, so kilobytes here, for a few minutes). On-demand queries at the 10 MiB
minimum (status polls, insert, two searches) plus the index's embedding work on 12 short descriptions: well under
$0.01.

## Result
**Second cloud run (2026-11-30, PR #181 merge): passed.**

| Measure | Result |
|---|---:|
| Expected product first, AI index (`AI.SEARCH`, default mode) | **7/9** |
| Same with `mode => 'HYBRID'` (Preview) | 3/9 |
| Word overlap (local) / day 44 generated column / day 46 rerank | 1/9 / 6-7/9 / 9/9 |
| First build to 100% coverage (11 rows) | 141 s |
| Late oat milk: searchable after coverage said 100% | 50 s, then ranked **#1** for "dairy-free milk for my coffee" |

Misses: "cold sweet dessert" put butter first (ice cream expected); "pasta sauce" put spaghetti first (marinara
expected). Hybrid mode did worse on these short shopper phrasings, which share few literal words with the shelf tags.
Embedding columns in the table: zero.

**First cloud run (2026-11-30, PR #180 merge): failed on the late row; fixed forward.** `CREATE AI INDEX ... (description)`
was accepted; the first build reached 100% coverage in **96 s** (67,606 logical bytes for 11 rows). After the oat
milk was inserted, `AI_INDEXES` reported 100% coverage **3 s** later with the byte count unchanged, but `AI.SEARCH`
did not return it yet (q9 top 3: whole milk, ice cream, butter), so the run failed the late-row check. The coverage
figures lag new rows. `cloud.sh` now polls the search itself until the new row is returned and annotates how long
that took, and the failure annotation now carries the score. The second run passed.

Local: the answer key and a word-overlap baseline (what `LIKE` would find): **1/9** queries right. The cloud run
reports the index build time, the AI-index score against day 44's 6-7/9, the hybrid-mode score and where the late
oat milk ranked. Numbers in [`result.json`](result.json).
