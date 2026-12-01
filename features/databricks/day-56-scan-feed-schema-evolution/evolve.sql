-- Day 56 Databricks: run between pipeline updates 1 and 2 (no full refresh).
-- The POS vendor starts sending online orders (a new channel column) and switches to 64-bit scan ids.
-- Column operations on a streaming table use ALTER TABLE (not ALTER STREAMING TABLE) and TYPE (not SET DATA TYPE).
-- {source}: the scan_feed Delta table (a regular Delta table: GA). {target}: the pipeline's streaming table (Beta).
ALTER TABLE {source} ADD COLUMN channel STRING COMMENT 'store or online';
ALTER TABLE {source} ALTER COLUMN scan_id TYPE BIGINT;
ALTER TABLE {target} ADD COLUMN channel STRING COMMENT 'store or online';
ALTER TABLE {target} ALTER COLUMN scan_id TYPE BIGINT;
