# Day 58 · Databricks · Weekly storage housekeeping from the table metrics history system table

**New platform feature:** the **table metrics history system table**, `system.storage.table_metrics_history`,
generally available per the [Databricks platform release notes, November 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/november)
on **2026-11-25** ([reference](https://docs.databricks.com/aws/en/admin/system-tables/table-metrics-history)). It
records, once a day, the storage of every Unity Catalog managed table, materialized view and streaming table:
`active_bytes`, `active_files`, `vacuumable_bytes`, `time_travel_bytes`, `predictive_optimization_enabled`,
`table_dropped_time` and more. Databricks runs the collection on serverless and pays for it; 13 months are kept.
System-schema guidance from the [`databricks-unity-catalog` skill](https://github.com/databricks/databricks-agent-skills/tree/main/skills/databricks-unity-catalog)
(`references/5-system-tables.md`).

## What it does
One SQL query turns the latest day into a to-do list for every live table:

| Action | Rule |
|---|---|
| `OPTIMIZE` | 100+ active files averaging under 16 MB (small files from streaming or frequent appends) |
| `VACUUM` | vacuumable bytes over 25% of active bytes, with predictive optimization off |
| `SHORTEN TIME TRAVEL` | time-travel bytes larger than the table itself (frequent MERGE or overwrite) |

with size, average file size and growth against the snapshot 7 days earlier. Dropped tables are left out. The query
is portable SQL, so it runs unchanged in DuckDB on an 8-day, 8-table grocery fixture
([`data/table_metrics_history.csv`](data/table_metrics_history.csv), same column names as the system table) and on
Databricks.

## Why it matters
Storage is the cost that keeps growing quietly: a streaming table of checkout scans that writes thousands of tiny
files, a raw orders table nobody vacuums, a basket table merged every hour whose time-travel history is bigger than
the table. Before this table, finding them meant running `DESCRIBE DETAIL` table by table. Now it is one query over a
system table, with history for growth.

## How to run
```bash
python features/databricks/day-58-storage-housekeeping-table-metrics/storage_report.py         # DuckDB, writes result.json
python features/databricks/day-58-storage-housekeeping-table-metrics/storage_report.py --sql   # the Databricks SQL
pytest -q tests/test_day58_databricks_table_metrics_history.py
```
`cloud.sh` (GitHub Actions) uses the Statement Execution API on the workspace's serverless SQL warehouse: the SQL over
the inlined fixture must equal the local DuckDB run row for row (else the run fails), then the same SQL runs on
`system.storage.table_metrics_history` for the last 14 days and prints counts only (no table names; logs are public).
A workspace that refuses compute, or a system schema that isn't readable, is a warning. Read-only; nothing is created.
Works on Free Edition (serverless SQL only), if the workspace exposes the `system.storage` schema.

## Cost
Two small statements on the serverless SQL warehouse (a few seconds each); the system table's collection is paid by
Databricks. Inside Free Edition limits.

## Result
Local (DuckDB, fixture snapshot 2026-12-02):

| Table | Type | Active MB | Files | Avg file MB | 7-day growth | Vacuumable MB | Time travel MB | Action |
|---|---|---|---|---|---|---|---|---|
| bronze.app_orders_raw | managed | 2,540.0 | 47 | 54.04 | +5.8% | 2,032.0 | 508.0 | VACUUM |
| bronze.pos_scans | streaming | 2,430.0 | 12,640 | 0.19 | +35.0% | 121.5 | 729.0 | OPTIMIZE |
| silver.basket_lines | managed | 1,570.0 | 37 | 42.43 | +4.7% | 157.0 | 2,512.1 | SHORTEN TIME TRAVEL |
| gold.store_inventory | streaming | 642.1 | 20 | 32.10 | +7.0% | 577.9 | 256.8 | OK (predictive optimization on) |
| silver.substitutions | managed | 405.1 | 2,820 | 0.14 | +35.0% | 182.3 | 121.5 | OPTIMIZE, VACUUM |
| gold.daily_sales | materialized view | 148.1 | 6 | 24.68 | +23.3% | 7.4 | 29.6 | OK |
| silver.catalog_products | managed | 40.0 | 4 | 10.01 | 0.0% | 0.8 | 4.0 | OK |

7 live tables (`price_feed_2025` was dropped on 11-28 and is left out): OPTIMIZE 2, VACUUM 2 (2,214.3 MB
reclaimable), shorten time travel 1, OK 3.

Cloud: not run yet. The workspace has refused compute since 2026-10-30 ("The request could not be processed by the
warehouse"), so this day is `built` until Shiva reactivates it.
