-- Day 63 Databricks: per-drop dedup and per-drop store totals for POS upload drops with streaming_batch_id()
-- (GA, Databricks platform release notes 2026-12-07; Databricks Runtime 19+, SQL function on serverless; streaming
-- tables in a Lakeflow pipeline need the PREVIEW channel). Every pipeline update reads one new drop, which is one
-- micro-batch. The batch ID is part of the DISTINCT / GROUP BY key, so both tables are stateless per micro-batch:
-- duplicates inside a drop (a register retrying its upload) go; a resend in a LATER drop is kept, on purpose.
-- {source} is the pos_drops Delta table outside the pipeline, read as a stream.
CREATE STREAMING TABLE scans_dedup
COMMENT 'POS scans with retried uploads removed within each drop (micro-batch)'
AS SELECT DISTINCT
  streaming_batch_id() AS batch_id,
  store_id, register_id, scan_id, sku, qty, price_cents
FROM STREAM({source});

CREATE STREAMING TABLE drop_store_totals
COMMENT 'Per drop and store: raw rows as uploaded, before dedup'
AS SELECT
  streaming_batch_id() AS batch_id,
  store_id,
  count(*) AS raw_rows,
  count(DISTINCT scan_id) AS distinct_scans,
  sum(qty * price_cents) AS raw_cents
FROM STREAM({source})
GROUP BY streaming_batch_id(), store_id;
