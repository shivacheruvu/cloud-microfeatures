-- Day 66 (Google Cloud): out-of-stock day bitmaps (4 BYTES = 28 days, MSB of byte 0 = 2026-11-09).
-- BIT_OR / BIT_AND / BIT_XOR accept BYTES of equal length (GA, Google Cloud release notes 2026-12-09).
-- The array placeholder below is filled by oos_bitmaps.py with the inlined store uploads; nothing is read from a table.
WITH uploads AS (
  SELECT * FROM UNNEST({uploads})
),
latest AS (
  SELECT * FROM uploads WHERE true
  QUALIFY version = MAX(version) OVER (PARTITION BY store, sku)
)
SELECT 'product' AS kind, sku AS k1, '' AS k2,
       TO_HEX(BIT_OR(oos)) AS any_store,      -- days at least one store was out
       TO_HEX(BIT_AND(oos)) AS every_store,   -- days every store was out: a supplier problem
       CAST(NULL AS STRING) AS resend_diff,
       BIT_COUNT(BIT_OR(oos)) AS any_store_days
FROM latest
GROUP BY sku
UNION ALL
-- BigQuery types an uncast null literal as INT64 in a set operation, so every null is cast explicitly
SELECT 'resend', store, sku, CAST(NULL AS STRING), CAST(NULL AS STRING),
       TO_HEX(BIT_XOR(oos)),                  -- version 1 XOR version 2 = the days the recount changed
       CAST(NULL AS INT64)
FROM uploads
WHERE version IN (1, 2)
GROUP BY store, sku
HAVING COUNT(*) = 2
ORDER BY kind, k1, k2
