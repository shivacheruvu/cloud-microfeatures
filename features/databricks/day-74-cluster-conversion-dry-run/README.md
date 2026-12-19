# Day 74 · Databricks · Which partitioned tables to convert to liquid clustering tonight? Ask the dry run

**New platform feature:** **liquid clustering conversion dry run**, per the
[Databricks platform release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december)
on **2026-12-11**: `ALTER TABLE ... REPLACE PARTITIONED BY WITH CLUSTER BY [(cols) | AUTO] DRY RUN` reports what
converting a partitioned table to liquid clustering would rewrite, without changing the table
([Convert a partitioned table to liquid clustering](https://docs.databricks.com/gcp/en/tables/convert-to-liquid-clustering),
Databricks Runtime 19+). It returns one row with a `metrics` struct: `filesRewrite {numFiles, totalSize}` (files that
don't contain all partition columns), `filesTotal {numFiles, totalSize}` and `rowTrackingBackfillNeeded`. It runs the
same validation as the conversion and reads Parquet footers.

## What it does
Three grocery tables are still Hive-style partitioned. Converting them to liquid clustering rewrites every data file
that doesn't physically carry the partition columns, which for a plain partitioned Delta table is all of them; files
written with UniForm (IcebergCompatV2 writes partition values into the files) are kept. The planner runs the dry run
for each table and converts the cheapest first while the rewrites fit tonight's budget (20 files):

| Table | Partitioned by | Becomes CLUSTER BY | Files to rewrite | Row-ID backfill | Decision |
|---|---|---|---|---|---|
| `deliveries` | supplier, week | supplier, delivered_at | **0 / 24** (UniForm since day one) | yes | convert tonight |
| `store_inventory` | store_id | store_id, sku | **6 / 18** (only the load before UniForm) | no | convert tonight |
| `pos_sales` | sale_date | store_id, sale_date | **30 / 30** | yes | weekend window |

Tonight: 6 of 20 budget files rewritten; `pos_sales` waits for the weekend.

Locally the three tables are written as real partitioned Parquet with DuckDB (the UniForm loads use
`WRITE_PARTITION_COLUMNS true`), and the dry run's rule is applied by reading each file's footer with pyarrow.

## Why it matters
Converting a big partitioned table can mean rewriting all of it. The dry run turns that into a number you can plan
with before you commit compute: which tables are nearly free to convert (files already carry the columns), which need
a maintenance window, and which will also backfill row IDs. It raises the same errors as the real conversion, so it
doubles as a pre-flight check.

## How to run
```bash
python features/databricks/day-74-cluster-conversion-dry-run/conversion_plan.py         # local model, plan, result.json
python features/databricks/day-74-cluster-conversion-dry-run/conversion_plan.py --sql   # the cloud scenario's SQL
pytest -q tests/test_day74_databricks_cluster_conversion_dry_run.py
```
`cloud.sh` (GitHub Actions) uses the serverless SQL warehouse through the Statement Execution API, in scratch schema
`workspace.cmf_day74_convert`: create `pos_sales` partitioned by `sale_date`, insert 3 days in 3 statements, then
`DRY RUN`. It **fails** unless `filesTotal` equals `DESCRIBE DETAIL`'s `numFiles` / `sizeInBytes`, `filesRewrite` is
every file, and the version and partitioning are unchanged afterwards. Then the real conversion must leave the table
unpartitioned, `clusteringColumns = [store_id, sale_date]` and every row in place. The schema is dropped at the end.
A refused workspace is a warning.

## Cost
Local: free. Cloud: a dozen small statements on the serverless SQL warehouse (Free Edition), seconds of compute.

## Result
Local: see the table above (`result.json`). **Cloud:** the Free Edition workspace has refused SQL statements since
late October (see the reports), so this day ships as `built`; the cloud run will tell.
