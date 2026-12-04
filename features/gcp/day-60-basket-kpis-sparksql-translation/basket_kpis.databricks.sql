-- Monthly basket KPIs per store, as written for Databricks SQL (Spark SQL dialect).
-- The DDL comes first so the BigQuery Migration Service knows the column types (Google's
-- bigquery-migration-sql-translator skill: give the translator the real object definitions).
CREATE TABLE grocery.scans (
  store_id STRING,
  basket_id STRING,
  scan_ts TIMESTAMP,
  sku STRING,
  qty INT,
  unit_price DECIMAL(10, 2),
  promo_discount DECIMAL(10, 2),
  is_void BOOLEAN
) USING DELTA
COMMENT 'Till scan lines, one row per scanned item';

SELECT
  store_id,
  date_format(scan_ts, 'yyyy-MM') AS sales_month,
  count(DISTINCT basket_id) AS baskets,
  sum(qty) AS items,
  round(sum(qty * unit_price - nvl(promo_discount, 0)), 2) AS net_sales,
  round(sum(qty * unit_price - nvl(promo_discount, 0)) / count(DISTINCT basket_id), 2) AS avg_basket,
  sum(if(promo_discount IS NOT NULL, 1, 0)) AS promo_lines,
  size(collect_set(sku)) AS distinct_skus
FROM grocery.scans
WHERE NOT is_void
GROUP BY store_id, date_format(scan_ts, 'yyyy-MM')
ORDER BY store_id, sales_month;
