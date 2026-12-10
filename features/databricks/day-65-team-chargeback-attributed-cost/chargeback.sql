-- Day 65 (Databricks): charge the grocery analytics SQL warehouse back to the teams that used it, from the
-- attributed cost system table (Beta, Databricks platform release notes 2026-12-08). Adapted from the
-- "Full warehouse chargeback" example in the docs: each team gets its attributed (active) DBUs, plus a share of the
-- warehouse's idle time in proportion to them, so the team totals add up to the bill.
-- Placeholders: {usage} = system.billing.usage, {attributed} = system.billing.attributed_cost, {since} = window start.
WITH warehouse_bill AS (
  SELECT
    workspace_id,
    usage_metadata.warehouse_id AS warehouse_id,
    SUM(usage_quantity) AS total_usage
  FROM {usage}
  WHERE usage_date >= {since}
    AND billing_origin_product = 'SQL'
    AND usage_metadata.warehouse_id IS NOT NULL
  GROUP BY 1, 2
),
team_active_usage AS (
  SELECT
    workspace_id,
    usage_metadata.sql.warehouse_id AS warehouse_id,
    COALESCE(granular_tags.query_tags['team'], 'untagged') AS team,
    COUNT(*) AS queries,
    SUM(active_usage_quantity) AS active_usage
  FROM {attributed}
  WHERE usage_date >= {since}
  GROUP BY 1, 2, 3
),
warehouse_active_usage AS (
  SELECT workspace_id, warehouse_id, SUM(active_usage) AS total_active_usage
  FROM team_active_usage
  GROUP BY 1, 2
)
SELECT
  t.team,
  SUM(t.queries) AS queries,
  ROUND(SUM(t.active_usage), 4) AS active_dbus,
  ROUND(SUM(t.active_usage * b.total_usage / NULLIF(w.total_active_usage, 0)), 4) AS charged_dbus
FROM team_active_usage t
  JOIN warehouse_active_usage w ON t.workspace_id = w.workspace_id AND t.warehouse_id = w.warehouse_id
  JOIN warehouse_bill b ON t.workspace_id = b.workspace_id AND t.warehouse_id = b.warehouse_id
GROUP BY 1
ORDER BY charged_dbus DESC, team
