# Day 60 · Databricks · Supplier enrichment that fills gaps in VARIANT attributes and never overwrites curated values

**New platform feature:** **`variant_insert` and `try_variant_insert`**, part of the new VARIANT manipulation
functions in Databricks SQL and Databricks Runtime 19+, per the
[Databricks platform release notes, November 2026](https://docs.databricks.com/en/release-notes/product/2026/november)
on **2026-11-19** ([variant_insert](https://docs.databricks.com/aws/en/sql/language-manual/functions/variant_insert),
[try_variant_insert](https://docs.databricks.com/aws/en/sql/language-manual/functions/try_variant_insert)). Day 57
used `variant_set`, `variant_delete`, `variant_array_append`, `variant_pick` and `try_variant_set` from the same
release; the insert pair is the one that matters for third-party data.

## What it does
Six catalog rows keep their attributes as one VARIANT. A supplier feed sends 15 items (`path`, `value`). Each one is
applied with

```sql
attrs = coalesce(try_variant_insert(attrs, path, value), attrs)
```

and `try_variant_insert(...) IS NULL` counts it as a conflict. The documented semantics do the work:

| Feed item | Behaviour | Result |
|---|---|---|
| `$.origin`, `$.roast`, `$.shelf_life_days` | new object field | inserted |
| `$.tags[2]` on a 2-tag array | index equal to the length | appended |
| `$.allergens[0] = "tree nuts"` | array insert shifts later elements right | `["tree nuts", "oats"]` |
| `$.nutrition.kcal_per_100g`, `$.certs[0]` | missing intermediate object / array | created |
| `$.price.cents`, `$.name`, `$.supplier.id` | field already exists (`VARIANT_DUPLICATE_KEY`) | conflict, curated value kept |
| `$.allergens.sesame` on an array | incompatible intermediate type (`VARIANT_PATH_TYPE_MISMATCH`) | conflict, later items still land |

`variant_set` would have overwritten the shelf price, the curated name and the supplier id. The same statement also
runs seven examples from the function reference pages (shift, padding with variant nulls, variant null vs SQL NULL,
duplicate key and type mismatch under `try_`).

## Why it matters
Supplier feeds are useful for gaps (origin, nutrition, certifications) and dangerous for curated fields (price, name).
Insert-only semantics give "fill, never overwrite" in one function call per item, with conflicts counted instead of
failing the whole batch, and without parsing the VARIANT into a STRUCT and rebuilding it.

## How to run
```bash
python features/databricks/day-60-supplier-enrichment-variant-insert/enrich.py          # local reference, writes result.json
python features/databricks/day-60-supplier-enrichment-variant-insert/enrich.py --sql    # the Databricks SQL
pytest -q tests/test_day60_databricks_variant_insert.py
bash features/databricks/day-60-supplier-enrichment-variant-insert/cloud.sh              # needs DATABRICKS_HOST / DATABRICKS_TOKEN
```
The cloud run is one read-only statement on the serverless SQL warehouse (Statement Execution API): rows are inlined,
nothing is created. Free Edition is enough.

## Cost
One small statement on the serverless SQL warehouse (seconds); nothing is stored.

## Result
Local reference of the documented semantics: **15 feed items on 6 rows: 11 inserted, 4 conflicts kept out, 0 curated
values overwritten**, all 6 rows enriched. The cloud run must return the same VARIANTs and conflict counts, and 7/7
documentation examples.
