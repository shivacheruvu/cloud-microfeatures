# Day 56 · Databricks · A checkout-scan streaming table changes columns without a full refresh

**New platform feature:** **schema evolution on streaming tables with `ALTER TABLE`** (Beta, Lakeflow Spark
Declarative Pipelines): `ADD COLUMN`, `DROP COLUMN`, `RENAME COLUMN` and `ALTER COLUMN ... TYPE` (widening) on an
existing streaming table, with no full refresh, checkpoint reset or re-ingestion. Before this, a streaming table only
changed shape through its `CREATE OR REFRESH` definition and a full refresh. Docs:
[Streaming table schema evolution](https://docs.databricks.com/aws/en/ldp/streaming-table-schema-evolution).
First documented in Databricks' agent skills on **2026-11-20**
([`streaming-table-schema-evolution.md`](https://github.com/databricks/databricks-agent-skills/blob/main/skills/databricks-pipelines/references/streaming-table-schema-evolution.md));
that is the date in the manifest, because the
[Databricks release notes](https://docs.databricks.com/aws/en/release-notes/product/2026/november) couldn't be read
from the build session (permission prompt timed out). The Beta is enabled by Databricks per workspace; it is not a
Previews-page toggle.

## What it does
A store chain's checkout scans land in a `scan_feed` Delta table and a streaming table `scans` reads it
(`SELECT * FROM STREAM(scan_feed)`, [`pipeline.sql`](pipeline.sql)).

1. **Round 1:** 8 in-store scans with 32-bit ids (1001-1008) and no channel. First pipeline update.
2. **The POS vendor changes two things:** online orders now carry a `channel` column, and the new POS numbers scans
   with 64-bit ids (`20261130000000001`...), which don't fit `INT`. [`evolve.sql`](evolve.sql):
   ```sql
   ALTER TABLE scan_feed ADD COLUMN channel STRING COMMENT 'store or online';
   ALTER TABLE scan_feed ALTER COLUMN scan_id TYPE BIGINT;
   ALTER TABLE scans     ADD COLUMN channel STRING COMMENT 'store or online';   -- streaming table: Beta
   ALTER TABLE scans     ALTER COLUMN scan_id TYPE BIGINT;
   ```
3. **Round 2:** 8 scans (4 online) with 64-bit ids. A normal update (`full_refresh: false`) picks them up.

Prerequisites from the skill, all set here: external metadata on the pipeline
(`pipelines.externalMetadata.enabled`), type widening on the table (`delta.enableTypeWidening` in its
`TBLPROPERTIES`), Unity Catalog. It sticks to add and widen, so no column mapping is needed. It uses `ALTER TABLE`,
not `ALTER STREAMING TABLE`, and `TYPE`, not `SET DATA TYPE`; the local test checks those rules.

**Must hold (cloud):** all 16 rows equal the local DuckDB reference (same `ALTER` statements), the 8 round-1 rows
are neither lost nor duplicated and have `channel` NULL, `scan_id` is `BIGINT` and `channel` `STRING`, and round 2 ran
without a full refresh.

## Why it matters
Upstream systems add fields and outgrow types. Without this, the streaming table needs a full refresh: every scan
is read again, the checkpoint resets, and anything the source has aged out is lost. Here the table keeps its history
and carries on.

## How to run
```bash
python features/databricks/day-56-scan-feed-schema-evolution/evolve.py          # local reference, writes result.json
python features/databricks/day-56-scan-feed-schema-evolution/evolve.py --sql    # pipeline and ALTER SQL
pytest -q tests/test_day56_databricks_streaming_schema_evolution.py              # no credentials needed
bash features/databricks/day-56-scan-feed-schema-evolution/cloud.sh              # GitHub Actions ($DATABRICKS_HOST/_TOKEN)
```

## Cost
Free Edition: a few SQL statements on the serverless starter warehouse and two short serverless pipeline updates on
16 rows. No charge on Free Edition. The pipeline, the workspace folder and the scratch schema are deleted on exit.

## Result
Local (DuckDB, same `ALTER` statements): **8 + 8 scans -> 16 rows, none lost or duplicated.** Without the `ALTER`,
**all 8** new scan ids overflow the `INT` column. After it, round-1 rows keep `channel` NULL; round 2 splits 4 online
($41.83) and 4 in store ($18.41). Numbers in [`result.json`](result.json).

The cloud run compares every row and both column types with the local reference. While the Free Edition workspace
refuses compute (since 10-30), it records a warning and the feature stays `built`. If the workspace runs but the Beta
isn't enabled, `ALTER TABLE` fails with `STREAMING_TABLE_OPERATION_NOT_ALLOWED.INVALID_ALTER`, also a warning.
