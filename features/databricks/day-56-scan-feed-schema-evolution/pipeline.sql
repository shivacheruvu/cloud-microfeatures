-- Day 56 Databricks: a checkout-scan streaming table whose columns change without a full refresh
-- (schema evolution on streaming tables with ALTER TABLE, Beta).
-- Implicit schema (SELECT *), so an ALTER TABLE on the target needs no change here. Type widening is on for this
-- table (needed for ALTER COLUMN ... TYPE); external metadata is on in the pipeline configuration (needed for any
-- column operation). Source: {source}, the scan_feed Delta table outside the pipeline (append-only, one row per scan).
CREATE OR REFRESH STREAMING TABLE scans
COMMENT 'Checkout scans, one row per scan; gains a channel column and a 64-bit scan_id without a full refresh'
TBLPROPERTIES ('delta.enableTypeWidening' = 'true')
AS SELECT * FROM STREAM({source});
