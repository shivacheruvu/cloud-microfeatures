# Day 64 · Databricks · Let OPTIMIZE EXTENDED pick the sales table's clustering key from the analysts' queries

**New platform feature:** **`OPTIMIZE ... EXTENDED`**, **Beta**, per the
[Databricks platform release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december)
on **2026-12-07** ("Choose clustering keys on demand with OPTIMIZE EXTENDED"): selects clustering columns for
automatic liquid clustering on demand, for benchmarks or as recommendations, instead of waiting for predictive
optimization's own schedule. Docs:
[Optimize table layout with OPTIMIZE EXTENDED](https://docs.databricks.com/aws/en/tables/operations/optimize-extended).
It needs a Unity Catalog managed table with predictive optimization, `CLUSTER BY AUTO` for key selection, `MODIFY`
or ownership, Databricks SQL or Runtime 19+, and a workspace admin must turn the Beta on in the **Previews** page. Keys
come from the last day of query history; small tables can be ineligible. Output columns: `operation_type`,
`operation_id`, `status`, `detail`.

## What it does
`pos_sales` has one row per store x day x department (3 stores x 30 days x 8 departments = 720 rows). The analysts'
workload is 12 queries: 8 by department ("how is dairy doing"), 3 by a date range, 1 by store.
[`layout_pick.py`](layout_pick.py):

- **Locally:** models every candidate layout as 8 equal files sorted by the candidate key with min/max stats; a query
  reads a file only when its predicate overlaps the file's range. The best average pruning wins (ties go to fewer
  columns). It also computes each workload answer; DuckDB builds the table from the same `range(720)` formula and must
  agree row for row.
- **In the cloud** (serverless SQL warehouse, Statement Execution API), in scratch schema `workspace.cmf_day64_layout`:
  1. `CREATE OR REPLACE TABLE pos_sales AS SELECT ... FROM range(720)`;
  2. runs the 12 workload queries (each tagged so the result cache can't serve it: cached queries don't count as
     history) and requires every answer to equal the local one;
  3. `ALTER TABLE ... ENABLE PREDICTIVE OPTIMIZATION`, `ALTER TABLE ... CLUSTER BY AUTO`, then
     **`OPTIMIZE workspace.cmf_day64_layout.pos_sales EXTENDED`**;
  4. checks the documented output columns and reports the `AUTO_CLUSTERING_COLUMN_SELECTION` (or
     `..._RECOMMENDATION`) row: the columns it chose versus the local pick, or its documented skip reason;
  5. drops the schema.

A refused workspace, or the Beta / predictive optimization not turned on, is a warning; the local model still stands.

## Why it matters
Picking clustering keys by hand is guesswork, and automatic liquid clustering used to choose them only on its own
schedule. `OPTIMIZE EXTENDED` makes the choice on demand from real query history, so a new table can be laid out for
how it is actually queried right after a representative workload, and a table on manual keys can get a recommendation
without being changed. Here the workload says "department" (58% of files skipped on average) far more than "date"
(18%) or "store" (14%).

## How to run
```bash
python features/databricks/day-64-sales-layout-optimize-extended/layout_pick.py        # local model, writes result.json
pytest -q tests/test_day64_databricks_optimize_extended.py                             # DuckDB + fake API, no credentials
bash features/databricks/day-64-sales-layout-optimize-extended/cloud.sh                # GitHub Actions
```

## Cost
A 720-row table, 12 small queries and one `OPTIMIZE EXTENDED` on serverless; predictive optimization compute is
billable but tiny on a table this size. Inside Free Edition's quota; the schema is dropped afterwards.

## Result (local model)
| Clustering key | Files read by a dept query | Files read by a week query | Avg pruning over 12 queries |
|---|---|---|---|
| **`dept`** (local pick) | 1 / 8 | 8 / 8 | **0.583** |
| `dept, sale_date` | 1 / 8 | 8 / 8 | 0.583 (tie, more columns) |
| `sale_date` | 8 / 8 | 2-3 / 8 | 0.177 |
| `sale_date, dept` | 8 / 8 | 2-3 / 8 | 0.177 |
| `store_id` | 8 / 8 | 4-7 / 8 (load order within a store) | 0.135 |

Workload answers (count, sales) are in [`result.json`](result.json), e.g. dairy 90 rows / $3,033.75, week 1 168 rows /
$5,980.65.

## Result (cloud)
Not run yet: the Databricks Free Edition workspace has refused compute since 2026-10-30 (see the daily reports).
