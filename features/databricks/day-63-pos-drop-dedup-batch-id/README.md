# Day 63 · Databricks · Retried POS uploads removed per drop with streaming_batch_id()

**New platform feature:** **`streaming_batch_id()`**, **GA**, per the
[Databricks platform release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december)
on **2026-12-07**: run aggregation, deduplication, sorting and window functions statelessly on each micro-batch,
without `foreachBatch`. The function returns a `BIGINT` that starts at 0 and goes up by one per micro-batch (a retried
batch keeps its ID). It must be used directly as a key: `GROUP BY`, window `PARTITION BY`, `SELECT DISTINCT`,
`dropDuplicates`. Databricks Runtime 19+; on serverless only the SQL function is available, and streaming tables in a
Lakeflow pipeline need the PREVIEW channel
([Run per-micro-batch operations with `streaming_batch_id()`](https://docs.databricks.com/aws/en/structured-streaming/streaming-batch-id)).

## What it does
Two stores' registers upload scans in drops. A register that times out retries its upload, so a drop can hold the same
scan two or three times; once in a while a register resends an old scan in a later drop. One serverless pipeline
([`pipeline.sql`](pipeline.sql)) holds two streaming tables:

```sql
CREATE STREAMING TABLE scans_dedup AS
SELECT DISTINCT streaming_batch_id() AS batch_id, store_id, register_id, scan_id, sku, qty, price_cents
FROM STREAM(pos_drops);

CREATE STREAMING TABLE drop_store_totals AS
SELECT streaming_batch_id() AS batch_id, store_id, count(*) AS raw_rows,
       count(DISTINCT scan_id) AS distinct_scans, sum(qty * price_cents) AS raw_cents
FROM STREAM(pos_drops)
GROUP BY streaming_batch_id(), store_id;
```

| Drop | Uploaded rows | Rows in `scans_dedup` | Retries removed | Note |
|---|---|---|---|---|
| 1 | 8 | 6 | 2 | S1 register R1 uploads its two scans twice |
| 2 | 6 | 5 | 1 | S2 R2 retries one scan; S1 R2 resends S1-0003 from drop 1 |
| 3 | 4 | 2 | 2 | one S1 scan uploaded three times |
| **All** | **18** | **13** | **5** | S1-0003 appears in drops 1 and 2: kept twice, on purpose |

Plain `SELECT DISTINCT` on a stream would need a state store and a watermark to remember every scan ever seen. With the
batch ID in the key, each drop is cleaned on its own and nothing is kept between batches. The cost of that choice is
visible: the late resend across drops is not caught, which is the documented behaviour (use `dropDuplicatesWithinWatermark`
or a MERGE when that matters).

## Why it matters
POS, IoT and app uploads retry. Most of the duplicates land in the same file or the same micro-batch, and until now
cleaning them in SQL meant either a stateful dedup (state grows, needs a watermark) or a Python `foreachBatch`. Per
micro-batch, in plain SQL streaming tables, is the cheap middle ground, and the per-drop totals table gives an
upload-quality view (rows as uploaded vs distinct scans per drop and store) for free.

## How to run
```bash
python features/databricks/day-63-pos-drop-dedup-batch-id/pos_drops.py --local   # Python + DuckDB; writes result.json
python features/databricks/day-63-pos-drop-dedup-batch-id/pos_drops.py --sql     # pipeline.sql with the source filled in
pytest -q tests/test_day63_databricks_streaming_batch_id.py
```
Locally the drop number stands in for the batch ID, and pure Python and DuckDB must agree after every drop.
`cloud.sh` (GitHub Actions, `$DATABRICKS_HOST` / `$DATABRICKS_TOKEN`) creates a scratch schema with the `pos_drops`
Delta table, uploads `pipeline.sql`, creates a serverless pipeline (PREVIEW channel, development mode), and for each
drop appends it, runs one update and compares both tables with the local state. Cloud batch IDs are mapped to drops
1-3 by rank, so the check doesn't depend on the exact numbers. An inactive workspace (compute refused) or the function
not being available is a **warning**; any difference from local is an **error**. The pipeline, the workspace folder
and the schema are deleted on exit.

## Cost
Databricks Free Edition: three short serverless pipeline updates and a few warehouse statements on 18 rows. Nothing is
kept.

## Result
Local (pure Python and DuckDB agree after every drop): **18 uploaded rows in 3 drops → 13 after per-drop dedup**,
5 retries removed with no state store; the one resend across drops (S1-0003) is kept. Value as uploaded $102.22, after
per-drop dedup $85.77.

Cloud: not run yet; the Free Edition workspace has refused compute since 2026-10-30 (see the daily reports).
