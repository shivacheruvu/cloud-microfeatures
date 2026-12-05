# Day 61 · Google Cloud · Shelf prices migrated from a DuckDB store POS to BigQuery, checked by the migration validation tool

**New platform feature:** the **migration validation service** in the BigQuery Migration Service, **Preview**, per the
[BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes) on **2026-11-19**: it verifies
schemas, aggregate metrics and row-level data between a source table and its migrated BigQuery table. It runs as
`gcloud alpha bq migration validation run` (the `bqms` component, Java 11+): the client queries the source over JDBC,
stages a row sample and source aggregates in Cloud Storage and starts a BigQuery Migration workflow; the backend
compares in BigQuery and writes `results.json`, a summary and a results dataset. Approach checked against Google's
[`bigquery-migration-validator`](https://github.com/google/skills/tree/main/skills/cloud/bigquery-migration-validator)
skill (DuckDB is a supported source dialect whose JDBC driver must be supplied; exit code 0 only means "staged", so wait
for the workflow; mismatches are findings, not failures).

## What it does
The source is a store POS shelf-price table (`main.shelf_prices` in DuckDB, 4 stores x 10 SKUs, keyed on
`store_id, sku`). The "migrated" BigQuery copy carries four defects a careless export/load really produces:

| Defect | Row | What happened |
|---|---|---|
| lost row | store 3, `SKU-OAT-1L` | dropped in the load |
| price typo | store 2, `SKU-EGG-12` | 3.49 became 3.94 (transposed digits) |
| promo flip | store 4, `SKU-BAN-1KG` | `on_promo` true became false (bad Y/N mapping) |
| date shift | store 1, `SKU-CHK-BRS` | `effective_on` moved one day (time-zone conversion) |

`cloud.sh` (GitHub Actions, keyless):
1. installs the `alpha` and `bqms` gcloud components (or a private SDK if the runner's component manager is off),
   downloads the DuckDB JDBC driver from Maven Central and installs the matching Python `duckdb`,
2. builds the DuckDB source file on the runner, creates a short-lived dataset with the defective BigQuery table, a
   results dataset and a staging bucket,
3. writes one validation config (`pos` DuckDB connection, BigQuery `target`, comparison keys `store_id, sku`,
   `strategy: brute_force`) and runs the schema and row-level (data) pillars; the aggregate pillar is not implemented
   for a DuckDB source yet (see the cloud runs below),
4. waits for the backend's `results.json` and checks it against the local reference: 40 source rows, 39 target rows,
   1 source-only row, and exactly one mismatched cell in each of `shelf_price`, `on_promo` and `effective_on`,
5. deletes the workflow, bucket and both datasets.

## Why it matters
Day 60 translated Databricks SQL to GoogleSQL; the other half of a migration is proving the data arrived intact. Row
counts alone would only catch the lost row. The validator's row-level pass joins on the business key and names the
exact cells that changed, while its aggregates (`SUM`, `COUNT`, `MIN`/`MAX` per column) cover every row cheaply.
Planting known defects is how you trust the check before using it on a real store migration.

## How to run
```bash
python features/gcp/day-61-shelf-price-migration-validation/validate_check.py     # local reference, writes result.json
pytest -q tests/test_day61_gcp_migration_validation.py
bash features/gcp/day-61-shelf-price-migration-validation/cloud.sh                # needs GCP_PROJECT_ID, gcloud auth, Java 11+
```
The local test builds the real DuckDB source, checks the Python reference against a DuckDB full outer join, checks the
BigQuery SQL and validator config, and checks that the `results.json` reader passes the right findings and fails an
`ERROR` run, a `COMPLETED` run, a missed lost row or a wrong per-column count.

## Cost
The validation tool itself has no separate charge; it runs BigQuery queries over a 39-row table and stages a few KB in
Cloud Storage. BigQuery: one DDL + insert (20 MiB cap) and the validator's comparison queries over a few KB: well under
a cent. Bucket, datasets and workflow are deleted every run.

## Result
Local reference: source 40 rows (prices sum 143.60), target 39 rows (140.96); 1 source-only row; mismatched cells
`shelf_price` 1, `on_promo` 1, `effective_on` 1 (3 changed rows). The cloud run must report the same.

**Cloud run 2026-12-04 (PR #189 merge): failed in source sampling.** The `alpha`/`bqms` components installed and the
validation client started, but it reported "1 table(s) failed sampling" and the annotation only kept the Java stack
tail. Fixed forward the same day: the client log's root-cause lines (messages and `Caused by`) are now printed, and
the source table is tried as `main.shelf_prices`, `shelf_prices` and `pos.main.shelf_prices`.

**Second run 2026-12-04 (PR #190 merge): the diagnostics worked.** A two-part name is read as `main.main.shelf_prices`
(DuckDB's catalog is the file name, `pos`), so only `pos.main.shelf_prices` sampled. With it the client sampled the
rows and then stopped at the aggregate pillar: `createAggregateTask(AggregationRequest) not implemented for this
dialect`. Fixed forward: the name is `pos.main.shelf_prices` and the run uses `--validation-types=schema,data`.

**Third run 2026-12-04 (PR #191 merge): passed.** The client sampled `pos.main.shelf_prices` and the backend
workflow finished in about 75 s with **`COMPLETED_WITH_MISMATCHES`**: source 40 rows, BigQuery 39, **1 source-only
row**, mismatched cells **`shelf_price` 1, `on_promo` 1, `effective_on` 1**: all four planted defects, equal to the
local reference. Bucket, datasets and workflow were deleted.
