# Day 54 · Databricks · Grocery catalog from a sparse supplier feed with AUTO CDC partial updates

**New platform feature:** **partial updates in AUTO CDC** (`COLUMNS TO UPDATE <status_column>`, Lakeflow Spark
Declarative Pipelines). A per-row `ARRAY<STRING>` column says which columns each change event writes: listed columns
are written, **including explicit NULLs**, and unlisted columns keep their value. It is mutually exclusive with
`IGNORE NULL UPDATES` and not supported with `STORED AS BITEMPORAL`. First documented in Databricks' agent skills on
**2026-11-20** ([`auto-cdc-sql.md`](https://github.com/databricks/databricks-agent-skills/blob/main/skills/databricks-pipelines/references/auto-cdc-sql.md),
Pattern 12; Python: `columns_to_update`), the same update as day 53's bitemporal CDC; that is the date in the
manifest, because the [Databricks release notes](https://docs.databricks.com/aws/en/release-notes/product/) couldn't
be read from the build session.

## What it does
A supplier feed ([`partial.py`](partial.py), `FEED`) sends 12 change events for a Thanksgiving catalog. Most carry
only the columns that changed; everything else arrives NULL. Each lists what it means to write in `updated_columns`:

| seq | SKU | writes | why |
|---|---|---|---|
| 1-4 | turkey, stuffing, cranberry, pie | all columns | new SKUs |
| 5 | turkey | `promo_price` = 0.99 | promo starts |
| 6 | stuffing | `price` = 3.29 | price change |
| 7 | turkey | `aisle` = frozen | moved aisle |
| 8 | turkey | `promo_price` = **NULL** | promo ends (deliberate NULL) |
| 9 | cranberry | `name` | rename |
| 10 | stuffing | `name`, `allergen_note` = **NULL** | reformulated gluten-free |
| 11 | pie | DELETE | discontinued |
| 12 | rolls | all columns | new SKU |

```sql
CREATE FLOW catalog_flow AS AUTO CDC INTO catalog
FROM STREAM({source})
KEYS (sku)
APPLY AS DELETE WHEN operation = 'DELETE'
SEQUENCE BY seq
COLUMNS TO UPDATE updated_columns
STORED AS SCD TYPE 1;
```

Round 1 lands events 1-6, round 2 events 7-12, with a pipeline update after each. **Must hold:** after each round,
every catalog cell (SKU x 5 columns) read from the target equals the local reference. Locally, a Python applier and a
DuckDB query straight from the feed (per column: the latest event that lists it) must agree.

For contrast (local only): a plain **full-row upsert** lets the NULLs of a sparse event wipe values it never meant to
touch, and **`IGNORE NULL UPDATES`** can never clear a value, so the ended promo and the old allergen note stay.

## Why it matters
Supplier and POS feeds often send "only what changed". Without a per-row column list you either lose data (full
upsert) or can't apply real NULLs (ignore nulls): a wrong promo price on the shelf, or a "contains wheat" label on a
gluten-free product. `COLUMNS TO UPDATE` replaces a hand-rolled sentinel-value-plus-cleanup view with one clause.

## How to run
```bash
python features/databricks/day-54-catalog-partial-updates/partial.py          # local references, writes result.json
python features/databricks/day-54-catalog-partial-updates/partial.py --sql    # pipeline SQL
pytest -q tests/test_day54_databricks_partial_updates.py                       # no credentials needed
bash features/databricks/day-54-catalog-partial-updates/cloud.sh               # GitHub Actions ($DATABRICKS_HOST/_TOKEN)
```

## Cost
Free Edition: a few SQL statements on the serverless starter warehouse and two short serverless pipeline updates on
12 rows. No charge on Free Edition. The pipeline, the workspace folder and the scratch schema are deleted on exit.

## Result
Local (Python = DuckDB from the feed, both rounds): **12 events (6 partial, 2 deliberate NULLs) -> 4 SKUs, 20 cells,
all right.** A full-row upsert gets **7 of 20 cells wrong** (the turkey loses its name, price and aisle to the
promo-end event; stuffing and cranberry lose price and aisle). `IGNORE NULL UPDATES` gets **2 wrong**: the turkey
keeps the 0.99 promo and the gluten-free stuffing keeps "contains wheat". Numbers in [`result.json`](result.json).

The cloud run compares every cell with the local reference. While the Free Edition workspace refuses compute (since
10-30), it records a warning and the feature stays `built`.
