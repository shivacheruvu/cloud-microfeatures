-- Day 54 Databricks: grocery catalog kept current from a sparse supplier feed with AUTO CDC partial updates
-- (COLUMNS TO UPDATE, Lakeflow Spark Declarative Pipelines).
-- Each change event carries only the columns that changed; every other column arrives NULL. updated_columns
-- (ARRAY<STRING>) lists, per event, exactly which columns to write: listed columns are written, including an
-- explicit NULL (a promo that ended, an allergen note that no longer applies); unlisted columns keep their value.
-- {source} is the catalog_feed Delta table outside the pipeline (append-only, one row per change event).
CREATE OR REFRESH STREAMING TABLE catalog
COMMENT 'Current grocery catalog per SKU, built from partial change events';

CREATE FLOW catalog_flow AS AUTO CDC INTO catalog
FROM STREAM({source})
KEYS (sku)
APPLY AS DELETE WHEN operation = 'DELETE'
SEQUENCE BY seq
COLUMNS TO UPDATE updated_columns
STORED AS SCD TYPE 1;
