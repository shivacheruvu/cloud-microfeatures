# Day 69 · Google Cloud · Chargeback labels on every BigQuery job of a Dataform pipeline

**New platform feature:** **Custom BigQuery job labels in Dataform** (GA): `defaultJobLabels` in
`workflow_settings.yaml` labels every BigQuery job a Dataform project runs, and `jobLabels` on an action overrides
or adds keys for that action's jobs; built-in assertions inherit their table's labels. Needs Dataform core 3.1.3 or
later and works with the open-source Dataform CLI (`dataform run --job-labels` adds run-level labels). Announced in the
[Google Cloud release notes](https://docs.cloud.google.com/release-notes) (Dataform) on **2026-12-04**.
Reference: [Label BigQuery jobs](https://docs.cloud.google.com/dataform/docs/label-bigquery-jobs).

## What it does
A four-model grocery pipeline in [`dataform/`](dataform) (Dataform core 3.2.1):

| Action | Type | Job labels (after merge) |
|---|---|---|
| `basket_lines` | table (27 POS lines, 3 stores, 2 days) | defaults + `team: data-eng`, **`cost_center: platform`** |
| `store_daily_sales` | table + uniqueKey / nonNull / rowConditions assertions | defaults + `team: store-ops`, **`cost_center: store-ops`** (the 2 assertion actions inherit it) |
| `aisle_mix` | table | defaults + `team: merch`, **`cost_center: merchandising`** |
| `store_leaderboard` | view, no `jobLabels` | defaults only: `program: cloud-microfeatures`, `feature_day: 69`, **`cost_center: grocery-analytics`** |

**Local** ([`chargeback_labels.py`](chargeback_labels.py)): reads the project, merges defaults and action labels the
way Dataform documents, checks the label rules (lowercase, 63 chars, no reserved prefixes, <= 32 per action), and
runs the same SQL in DuckDB. [`compiled_labels.json`](compiled_labels.json) is the real Dataform CLI 3.2.1
`compile --json` output for the labels; the test requires the local plan to equal it.

**Cloud** ([`cloud.sh`](cloud.sh), GitHub Actions, keyless): installs `@dataform/cli@3.2.1`, compiles (labels must
equal the plan; a `goog-` label key must be refused at compile), runs the project into a short-lived dataset with
Application Default Credentials and `--job-labels run_id=<dataset>`, then reads this run's jobs back from
`region-us.INFORMATION_SCHEMA.JOBS_BY_USER`: the top-level jobs must show exactly the 4 planned label sets (ignoring
`run_id` and `dataform_*` system keys), `cost_center` on every job, with a job and bytes-billed tally per cost center.
Finally the four models' rows in BigQuery must equal DuckDB. The dataset is deleted on exit.

## Why it matters
Without job labels, a shared pipeline's BigQuery spend shows up as one service account. With one line of config per
model, `INFORMATION_SCHEMA.JOBS` and the billing export split the cost by team and cost center, including the
assertion queries that used to land in nobody's bucket.

## How to run
```bash
python features/gcp/day-69-dataform-chargeback-labels/chargeback_labels.py   # local plan + DuckDB, writes result.json
pytest -q tests/test_day69_gcp_dataform_job_labels.py
GCP_PROJECT_ID=... bash features/gcp/day-69-dataform-chargeback-labels/cloud.sh   # needs node/npm, gcloud, bq
```

## Cost
About ten small BigQuery jobs on a few KB (billed at the 10 MiB minimum each, ~100 MiB in total, inside the
1 TiB/month free tier) plus one `JOBS_BY_USER` query per attempt: well under $0.01. The Dataform CLI and job labels are
free; nothing is kept.

## Result (local)
| Store | Baskets | Revenue | Top aisle |
|---|---|---|---|
| chi01 | 4 | $61.90 | bakery ($31.43) |
| chi02 | 6 | $61.66 | produce ($28.27) |
| chi03 | 5 | $93.95 | dairy ($38.90) |

6 actions, 4 distinct label sets; by cost center: store-ops 3 (table + 2 assertions), platform 1, merchandising 1,
grocery-analytics 1 (defaults only). Total revenue $217.51.

**Cloud (2026-12-12, merge of #211): labels ran and matched; row check fixed forward.** The CLI's compiled labels
equalled the plan, the `goog-` key was refused at compile ("key cannot start with reserved prefix"), and the run's
**8 top-level jobs** showed exactly the 4 planned label sets with `cost_center` on every job: store-ops 5 jobs
(table + assertion jobs, 30 MiB billed), merchandising 1 (10 MiB), platform 1, grocery-analytics 1. No `dataform_*`
system labels (those are added only when Dataform runs inside Google Cloud). The final row comparison then stopped
because DuckDB isn't preinstalled in the gcp job; `cloud.sh` now installs it before that step.

**Cloud (2026-12-13, merge of #212): ran and matched end to end.** Same labels result (8 jobs, 4 label sets = plan,
`goog-` refused), and the four models' rows in BigQuery equal DuckDB: basket_lines 27, store_daily_sales 6,
aisle_mix 10, store_leaderboard 3.

**Fix forward (2026-12-13):** the 12-13 morning re-run reported `basket_lines differs from local` after passing on
the two runs before. Cause: `basket_lines` ties on its sort key (basket b015 has two bagels lines), so BigQuery may
return those two rows in either order. The row check now compares rows as sorted multisets, and a test swaps the tied
rows. The data and labels were never wrong.
