# Day 75 · Google Cloud · Out-of-stock substitutes with VECTOR_SEARCH's single query syntax

**New platform feature:** **single query syntax for `VECTOR_SEARCH`**, **GA**, per the
[BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes) on **2026-12-16**: `VECTOR_SEARCH`
accepts a single-query form for searching one vector, which the notes say improves query performance. Instead of
building a one-row query table, the vector goes straight into the call as `query_value => [...]`
([search functions reference](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/search_functions)).
Day 64 used `query_value` as the way into hybrid search (Preview); today the single form itself is the subject,
checked against the batch form and an exact local answer.

## What it does
Sixteen products are on the shelf and four are out of stock (oat milk, kettle potato chips, vanilla ice cream, cream
cheese; all sizes made up). Every product has a small hand-made "shelf profile" embedding with five numbers (dairy,
sweet, savory, crunchy, plant-based), so no model is needed and the right answer can be worked out exactly. For each
missing item the store wants the 3 nearest in-stock products by cosine distance:

```sql
SELECT 'OAT-M' AS wanted, base.sku, distance
FROM VECTOR_SEARCH(
    TABLE mf_day75_x.shelf, 'embedding',
    query_value => [0.3, 0.3, 0.0, 0.0, 0.9],
    top_k => 3, distance_type => 'COSINE')
```

Four of these run in one query (`UNION ALL`). The same four searches also run once in the older batch form
(`TABLE wanted` as the query table, `query_column_to_search => 'embedding'`). Both must equal the local answer: same
SKUs in the same order and distances within 1e-9. A substitute closer than 0.10 is offered to the shopper; an item
with none is flagged for reorder.

## Why it matters
Substitutes are looked up one item at a time: a picker at the shelf, an app showing "try this instead". The single
form fits that call exactly: no temporary query table, one vector in, the nearest rows out, and Google says it runs
faster. The batch form stays the right tool for scoring a whole list at once.

## How to run
```bash
python features/gcp/day-75-out-of-stock-substitutes/substitutes.py                     # local answer key, result.json
python features/gcp/day-75-out-of-stock-substitutes/substitutes.py --sql single DATASET  # the single-form SQL
pytest -q tests/test_day75_gcp_vector_search_single.py
```
The local run computes the answer twice, in pure Python and with DuckDB's `list_cosine_distance`, and refuses to run
if any top-3 boundary is a near-tie (so the cloud answer can't flip on rounding). `cloud.sh` (GitHub Actions, keyless)
creates a short-lived dataset, the two tables, runs the single-form query and the batch-form query, and **fails**
unless both equal the local answer. The dataset is deleted on exit (tables expire after an hour).

## Cost
Three on-demand queries on 20 tiny rows (10 MiB minimum each, capped at 20 MiB billed), no model calls: a fraction
of a cent per run, inside the free trial.

## Result
Local answer key (cosine distance):

| Out of stock | 1st substitute | 2nd | 3rd | Within 0.10 |
|---|---|---|---|---|
| Oat milk | Soy milk (0.0012) | Almond milk (0.0037) | Coconut yogurt (0.0111) | 3 |
| Kettle potato chips | Pretzel twists (0.0039) | Tortilla chips (0.0068) | Peanut butter (0.2813) | 2 |
| Cream cheese | Greek yogurt (0.0315) | Sharp cheddar (0.0351) | Whole milk (0.0906) | 3 |
| Vanilla ice cream | 2% milk (0.1834) | Whole milk (0.1893) | Butter cookies (0.1981) | **0: reorder** |

8 substitutes to offer; vanilla ice cream has no close substitute on the shelf.

**Cloud, first run (2026-12-18, merge of PR #235): passed.** The 4 single-form searches (one query) and the batch
form both returned exactly the local answer: same 12 rows, same order, largest distance difference 2.2e-16. Wall clock
including `bq` start-up: 2 s for the single-form query, 3 s for the batch form; on 16 rows that says little about the
promised speed-up, only that the simpler call gives identical answers.
