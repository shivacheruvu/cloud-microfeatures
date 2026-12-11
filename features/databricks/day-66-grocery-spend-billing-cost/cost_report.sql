-- Databricks SQL, read-only. Same text runs locally in DuckDB on look-alike tables.
SELECT date_trunc('month', usage_start_time)::DATE AS month,
       ROUND(SUM(list_cost), 2) AS list_usd,
       ROUND(SUM(effective_cost), 2) AS effective_usd,
       ROUND(SUM(CASE WHEN charge_type = 'ADD_ON' THEN effective_cost ELSE 0 END), 2) AS add_on_usd,
       ROUND(SUM(CASE WHEN record_type = 'ORIGINAL' THEN effective_cost ELSE 0 END), 2) AS originals_only_usd
FROM system.billing.cost
WHERE usage_start_time >= current_date() - INTERVAL 60 DAYS
GROUP BY 1 ORDER BY 1
;
SELECT COALESCE(u.custom_tags['team'], '(untagged)') AS team,
       ROUND(SUM(c.list_cost), 2) AS list_usd,
       ROUND(SUM(c.effective_cost), 2) AS effective_usd
FROM system.billing.cost c JOIN system.billing.usage u ON c.related_usage_record_id = u.record_id
WHERE c.usage_start_time >= current_date() - INTERVAL 60 DAYS
GROUP BY 1 ORDER BY effective_usd DESC
;
WITH d AS (
  SELECT record_id, list_cost, effective_cost,
         COALESCE(MAX(CASE WHEN x.name = 'Promotional' THEN x.value END), 0) AS promo,
         COALESCE(MAX(CASE WHEN x.name = 'Contractual' THEN x.value END), 0) AS contract
  FROM (SELECT record_id, list_cost, effective_cost, explode(applicable_discounts) AS x
        FROM system.billing.cost WHERE usage_start_time >= current_date() - INTERVAL 60 DAYS AND applicable_discounts IS NOT NULL) t
  GROUP BY record_id, list_cost, effective_cost)
SELECT COUNT(*) AS discounted_rows,
       COUNT_IF(ABS(effective_cost - list_cost * (1 - promo) * (1 - contract)) > 0.01) AS compound_mismatches,
       COUNT_IF(ABS(effective_cost - list_cost * (1 - promo - contract)) > 0.01) AS additive_mismatches
FROM d;
