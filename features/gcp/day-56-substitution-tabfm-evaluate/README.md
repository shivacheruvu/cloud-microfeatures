# Day 56 · Google Cloud · Will the shopper accept the substitute? TabFM v1.1 scored with `AI.EVALUATE`

**New platform feature:** **TabFM v1.1 as the default model for `AI.PREDICT` and `AI.EVALUATE`** (Preview,
**2026-11-23**), used here through `AI.EVALUATE`'s tabular mode: pass `label_col` (instead of `data_col` /
`timestamp_col`) and BigQuery predicts the second table zero-shot from the first and scores it against its labels.
A `STRING` or `BOOL` label means classification metrics. From the
[BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes), November 23, 2026 entry (read on
an earlier day; the page timed out on a permission prompt in today's run). The `label_col` form comes from the
[BigQuery DataFrames source](https://github.com/googleapis/python-bigquery-dataframes)
(`bigframes.bigquery.ai.evaluate(df1, df2, label_col=...)`) and the `model => 'TabFM 1.0'` pin from Google's
[bigquery-ai-ml skill](https://github.com/google/skills/tree/main/skills/cloud/bigquery-ai-ml). Day 9 used TabFM
(v1.0) for regression through `AI.PREDICT`; day 12 used `AI.EVALUATE` for TimesFM forecasts. This is the first
TabFM classification and the first TabFM score straight from `AI.EVALUATE`.

## What it does
When an online-grocery picker can't find an item, they pick a substitute; the shopper accepts or rejects it at the
door. [`data/substitutions.csv`](data/substitutions.csv) holds 200 substitutions: category, the substitute's price
change (%), same brand or not, size ratio, organic swapped for conventional, and `accepted` (BOOL). 160 are the
context, 40 from the following week are held out. One query scores TabFM on the held-out week:

```sql
SELECT * FROM AI.EVALUATE(
  (SELECT * FROM UNNEST([STRUCT('dairy' AS category, 12.4 AS price_change_pct, TRUE AS same_brand,
                                1.0 AS size_ratio, FALSE AS organic_to_conventional, TRUE AS accepted), ...])),
  (SELECT * FROM UNNEST([ ...40 held-out rows, same columns... ])),
  label_col => 'accepted')
```

No `CREATE MODEL`, no stored model, no dataset: the rows are inlined. A second, warning-only query adds
`model => 'TabFM 1.0'` to compare the previous version on the same split.

## Why it matters
Substitution acceptance drives refunds and repeat orders, and the drivers change by season. Checking whether a
model is good enough used to mean training one, then `ML.EVALUATE`, then deleting it. `AI.EVALUATE` with TabFM gives
the score in one query from the tables you already have, and the model-version pin shows whether the new default
moved the number.

## How to run
```bash
python features/gcp/day-56-substitution-tabfm-evaluate/subs.py --local    # baselines; writes result.json
python features/gcp/day-56-substitution-tabfm-evaluate/subs.py --sql      # print the BigQuery query
pytest -q tests/test_day56_gcp_tabfm_evaluate.py
```
`cloud.sh` runs in GitHub Actions (keyless). TabFM isn't deterministic, so the check is on properties: an accuracy
metric must come back with an empty `ai_evaluate_status`, and it must beat the majority baseline (an error
otherwise). It warns if TabFM is more than 0.10 below the local logistic regression, or if the TabFM 1.0 comparison
is refused.

## Cost
A few KB of inlined data per query, two queries, capped at 20 MiB billed each. Nothing is created. TabFM moved to
token-based pricing on 2026-10-30; 200 short rows is a fraction of a cent.

## Result
Local, on the 40 held-out substitutions (40% accepted):

| Method | Accuracy |
|---|---|
| Majority ("reject everything") | 60% |
| Same-brand rule (accept only same-brand swaps) | 70% |
| Logistic regression, pure Python, fitted on the 160 | 80% |
| TabFM v1.1 via `AI.EVALUATE` (cloud, default model) | **77.5%** (precision 0.818, recall 0.562, F1 0.667) |
| TabFM 1.0 via `AI.EVALUATE` (cloud, `model => 'TabFM 1.0'`) | 80% |

First cloud run, 2026-11-29: both queries were accepted, `ai_evaluate_status` was empty, and the tabular mode
returned four metrics: `accuracy`, `precision`, `recall`, `f1_score`. TabFM beat the majority baseline and the
same-brand rule zero-shot, and sat within a point or so of a logistic regression fitted on the same 160 rows. On this
split the new default, v1.1, scored one substitution worse than v1.0 (31 vs 32 of 40), which is within run-to-run
noise for 40 rows, so the check stays on properties. Recall 0.56 means TabFM is cautious: it misses accepted swaps
more often than it wrongly predicts acceptance. Full numbers in [`result.json`](result.json).
