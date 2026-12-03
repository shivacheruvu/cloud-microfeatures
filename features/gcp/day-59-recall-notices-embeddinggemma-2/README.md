# Day 59 · Google Cloud · Long recall bulletins matched to the recalled product with embeddinggemma-2

**New platform feature:** the built-in **`embeddinggemma-2`** model in BigQuery's `AI.EMBED`, **Preview**, per the
[BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes) on **2026-11-23**: "This model
supports an 8,192-token context window and is designed for embedding long text and code at scale directly in BigQuery."
It is picked with `model => 'embeddinggemma-2'` like day 53's `embeddinggemma-300m`
([AI.EMBED reference](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/bigqueryml-syntax-ai-embed)),
which the reference page lists with a 2,048-token maximum sequence length and "best for short strings". No
`CREATE MODEL`, no connection, no Vertex AI endpoint. Syntax checked against Google's
[`bigquery-ai-ml` skill](https://github.com/google/skills/tree/main/skills/cloud/bigquery-ai-ml).

## What it does
Suppliers send recall bulletins on one standard template: purpose, timing, shelf removal, counting, customer notices,
disposal, verification and the 90-site distribution list (about 3,200 words, an estimated 3,900-4,600 tokens). Only
the last section, **Affected product**, says what is recalled and why: spinach with E. coli, smoked salmon with
Listeria, peanut butter with Salmonella, frozen berries with hepatitis A, a brie withdrawal, bagels with undeclared
milk. Six bulletins ([`data/notices.json`](data/notices.json), template in
[`data/bulletin_template.txt`](data/bulletin_template.txt)) and six catalog products are embedded with the same model
and every bulletin is matched to its nearest product:

```sql
ne AS (SELECT notice_id, AI.EMBED(text, model => 'embeddinggemma-2') AS e FROM notices),
pe AS (SELECT sku, AI.EMBED(name, model => 'embeddinggemma-2') AS e FROM products)
SELECT ne.notice_id, pe.sku, 1 - COSINE_DISTANCE(ne.e.result, pe.e.result) AS sim
FROM ne CROSS JOIN pe
```

Every bulletin shares 95% of its text, so a product that happens to resemble the template could top every row. The
match is therefore also taken on **centred** scores (each product's score minus its mean over the six bulletins). The
query also returns, per bulletin, its highest cosine to any other bulletin: if a model stopped reading at token 2,048,
the six bulletins would embed (almost) identically.

## Why it matters
Recall bulletins, supplier specs, policies and recipes are long, and the part that matters is often at the end. A
2,048-token embedding model sees only the boilerplate of these bulletins. embeddinggemma-2 reads up to 8,192 tokens,
so the whole bulletin can be embedded in BigQuery without chunking it first (day 43's `AI.CHUNK_DOCUMENT`).

## How to run
```bash
python features/gcp/day-59-recall-notices-embeddinggemma-2/recall_match.py                       # local, writes result.json
python features/gcp/day-59-recall-notices-embeddinggemma-2/recall_match.py --sql embeddinggemma-2  # the BigQuery SQL
pytest -q tests/test_day59_gcp_embeddinggemma_2.py
```
Embeddings can't run locally, so the local run builds the bulletins, checks where the affected section starts, and
scores a word-overlap baseline on the full text and on only the first 2,048 tokens. `cloud.sh` (GitHub Actions,
keyless) runs the query with `embeddinggemma-2` and then with `embeddinggemma-300m`. It **fails** if the
embeddinggemma-2 query fails, any embedding has an error status, sizes differ, a score is outside [-1, 1], two
bulletins embed the same (cosine >= 0.999), or fewer than 4 of 6 bulletins match their product (raw or centred). Fewer
than 6 is a warning. The embeddinggemma-300m run is warning-only. Nothing is created or left behind.

## Cost
Two queries over inlined text (0 bytes scanned), each capped at 20 MiB billed. embeddinggemma-2 is charged as
BigQuery compute plus model input tokens: 12 embeddings of about 25,000 tokens in all per run. A fraction of a cent,
inside the free trial.

## Result
Local: each bulletin is about 3,900-4,600 estimated tokens; the affected section starts at character 19,518, so the
first 2,048 tokens of all six bulletins are identical. Word overlap on the full text matches **6 of 6**; on the first
2,048 tokens it matches **0 of 6** (every bulletin goes to the same product).

**Cloud, first run (2026-12-02, merge of PR #185): passed.** All 36 pairs scored by both models, 768 dimensions,
no error status.

| Model | Max sequence | Bulletins that embed alike (max cosine between two) | Top-1 raw | Top-1 centred |
|---|---|---|---|---|
| Word overlap, full text (local) | n/a | n/a | 6 of 6 | n/a |
| Word overlap, first 2,048 tokens (local) | n/a | identical | 0 of 6 | n/a |
| **`embeddinggemma-2`** | 8,192 tokens | **0.9854** (all six distinct) | **6 of 6** | **6 of 6** |
| `embeddinggemma-300m` | 2,048 tokens | **1.0** (identical) | 1 of 6 | 0 of 6 (all ties) |

embeddinggemma-300m accepted the ~4,000-token bulletins without an error status, but its six embeddings were
identical: it read only the shared template, so every bulletin went to the same product. embeddinggemma-2 read the
whole bulletin and matched all six (spinach, smoked salmon, peanut butter, frozen berries, brie, bagels), raw and
centred, even with 95% of each text shared. For long documents, the 2,048-token model silently truncates; the new
model removes the need to chunk documents of this size first.
