# Day 60 · Google Cloud · A Databricks SQL basket-KPI query translated to GoogleSQL and checked in BigQuery

**New platform feature:** **Databricks and Spark SQL translation** in the BigQuery Migration Service, **Preview**, per
the [BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes) on **2026-11-24**: the
Migration Service translates Databricks SQL and Spark SQL 3.x / 4.x to GoogleSQL and extracts Databricks schema
metadata ([Databricks and Apache Spark SQL translation reference](https://docs.cloud.google.com/bigquery/docs/migration/databricks-sql)).
The API task type is `SparkSQL2BigQuery_Translation` (or `Translation_SparkSQL2BQ`), used through the interactive
translation workflow of the [translation API](https://docs.cloud.google.com/bigquery/docs/api-sql-translator). Approach
checked against Google's [`bigquery-migration-sql-translator`](https://github.com/google/skills/tree/main/skills/cloud/bigquery-migration-sql-translator)
skill: send the real DDL with the query, scan the output for `ERROR_TYPE`, and run the result rather than trusting it.

## What it does
[`basket_kpis.databricks.sql`](basket_kpis.databricks.sql) is written the way a Databricks user would: a Delta
`CREATE TABLE ... USING DELTA COMMENT ...` with `DECIMAL(10, 2)` prices, then a monthly basket-KPI query per store using
`date_format(scan_ts, 'yyyy-MM')`, `nvl(promo_discount, 0)`, `if(...)`, `size(collect_set(sku))`, `round` and
`count(DISTINCT ...)`, voided lines excluded. `cloud.sh`:

1. enables `bigquerymigration.googleapis.com` if needed (free),
2. creates an interactive translation workflow with the whole file as a literal, polls it, then **deletes** it,
3. splits the translated GoogleSQL into the DDL and the query, scans it for `ERROR_TYPE`, and points `grocery.scans`
   at a short-lived dataset,
4. runs the **translated DDL** in BigQuery, inserts the 58 fixture scan lines, runs the **translated query**,
5. checks the 6 store-month rows against the local Databricks-semantics reference (counts exact, money within half a
   cent, order kept) and prints which Spark functions became which GoogleSQL ones. The dataset is deleted on exit.

## Why it matters
Grocery analysts on both platforms (this repo has run a Databricks and a Google Cloud track for 60 days) write the
same KPIs twice. The translator turns Databricks SQL into GoogleSQL with one API call; running the translated DDL and
query on the same rows is the cheap way to prove the translation kept the meaning before anyone trusts it.

## How to run
```bash
python features/gcp/day-60-basket-kpis-sparksql-translation/translate_check.py      # local reference, writes result.json
pytest -q tests/test_day60_gcp_sparksql_translation.py
bash features/gcp/day-60-basket-kpis-sparksql-translation/cloud.sh                    # needs GCP_PROJECT_ID + gcloud auth
```
The local test checks the reference against DuckDB, the workflow request, parsing and retargeting of a sample
translation, and that the check passes good rows and fails wrong, missing or reordered ones.

## Cost
Translation is free. BigQuery: one DDL, one 58-row insert and one query over a few KB, each capped at 20 MiB billed:
well under a cent. The migration workflow and the dataset are deleted every run.

## Result
Local reference over 58 synthetic scan lines (2 voided, 20 promo lines kept): **6 store-month rows**, net sales
269.84 in total, top average basket S03 2026-11 at 20.77. The cloud run must reproduce them from the translated SQL.

**Cloud run 2026-12-03 (PR #187 merge): passed on the first run.** The API accepted task type
`SparkSQL2BigQuery_Translation`; the translator logged 8 messages, 0 errors, and no `ERROR_TYPE`. The translated DDL
created the table, and the translated query returned **6/6 store-month rows equal** to the Databricks-semantics
reference. Mappings seen: `date_format(scan_ts, 'yyyy-MM')` → `format_timestamp('%Y-%m', scan_ts)`, `nvl` →
`coalesce`, `if` kept as `if`, `size(collect_set(sku))` → `array_length(array_agg(DISTINCT sku))`, `GROUP BY` by
position. The workflow and dataset were deleted.
