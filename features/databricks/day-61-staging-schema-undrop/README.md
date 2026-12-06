# Day 61 · Databricks · Get a dropped grocery staging schema back with `UNDROP SCHEMA`

**New platform feature:** **`UNDROP CATALOG` and `UNDROP SCHEMA`** (GA, 2026-12-03): "Recover dropped Unity Catalog
catalogs or schemas, and list dropped objects", on Databricks SQL and Databricks Runtime 19+. From the
[Databricks platform release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december.md)
([UNDROP SCHEMA](https://docs.databricks.com/aws/en/sql/language-manual/sql-ref-syntax-ddl-undrop-schema.md),
[SHOW SCHEMAS DROPPED](https://docs.databricks.com/aws/en/sql/language-manual/sql-ref-syntax-aux-show-schemas-dropped.md)).
Serverless SQL, so it fits Databricks Free Edition (schemas in the `workspace` catalog; `UNDROP CATALOG` needs
`CREATE CATALOG`, which Free Edition users don't have, so this day uses the schema half).

## What it does
`workspace.cmf_day61_staging` holds the two managed tables the nightly price load reads, `shelf_prices` (10 rows) and
`promo_calendar` (5 rows), plus a comment ([`data/staging.json`](data/staging.json)). Someone runs
`DROP SCHEMA ... CASCADE`. The recovery is two-phase, because only the schema comes back with `UNDROP SCHEMA`:

```sql
DROP SCHEMA workspace.cmf_day61_staging CASCADE;                -- the accident
SHOW SCHEMAS DROPPED IN workspace;                              -- schema_id, schema_name, deleted_at, ...
UNDROP SCHEMA WITH ID '<schema_id recorded at creation>';       -- owner, comment, grants, tags; no tables yet
SHOW TABLES DROPPED IN workspace.cmf_day61_staging;             -- tableid, tablename, ...
UNDROP TABLE WITH ID '<table_id>';                              -- once per recorded table
```

[`undrop_schema.py`](undrop_schema.py) records the schema and table IDs over the Unity Catalog REST API when it
creates them, snapshots both tables (rows, price / discount checksum, distinct SKUs), drops the schema, and picks what
to undrop **by recorded ID, not by name**: every daily run leaves a dropped copy named `cmf_day61_staging` for 7
days, and a by-name `UNDROP` restores the most recent one, which is not always the one you meant. The planner refuses
when a live schema has the name (`UC_UNDROP_RESOURCE_NAME_ALREADY_EXISTS`) or the ID isn't recoverable, and retries
`UC_UNDROP_RESOURCE_NOT_READY`. The run then requires: snapshots before and after equal the local reference, the
schema keeps its ID and comment, **0 tables are back until `UNDROP TABLE`** (the documented behaviour), and each
table keeps its ID. The schema is dropped again on exit.

## Why it matters
Before, a `DROP SCHEMA ... CASCADE` could be recovered table by table only if the schema still existed; with the
schema gone there was nowhere to `UNDROP TABLE` into, so it had to be recreated by hand with its comment, grants and
tags. Now the schema and then its tables come back as they were, for 7 days.

## How to run
```bash
python features/databricks/day-61-staging-schema-undrop/undrop_schema.py          # reference, writes result.json
python features/databricks/day-61-staging-schema-undrop/undrop_schema.py --sql    # the setup and snapshot SQL
pytest -q tests/test_day61_databricks_undrop_schema.py                            # planner + DuckDB run of the SQL
bash features/databricks/day-61-staging-schema-undrop/cloud.sh                    # GitHub Actions, Databricks secrets
```

## Cost
About 15 short statements on the serverless SQL warehouse (Free Edition, no charge) and a few REST calls. Two tables
of 15 rows; the dropped copy is purged by Databricks after 7 days.

## Result (local reference)
| Table | Rows | Checksum | Distinct SKUs |
|---|---|---|---|
| shelf_prices | 10 | 3,326 (price cents) | 6 |
| promo_calendar | 5 | 260 (discount cents) | 5 |

Both tables must read back exactly like this before the drop and after `UNDROP SCHEMA` + `UNDROP TABLE`.
