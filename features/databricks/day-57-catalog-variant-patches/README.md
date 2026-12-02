# Day 57 · Databricks · Nightly catalog patches inside a VARIANT column

**New platform feature:** **VARIANT manipulation functions** in Databricks SQL and Databricks Runtime 19+
(**2026-11-19**): `variant_set`, `variant_insert`, `variant_delete`, `variant_array_append`, `variant_pick`,
`variant_strip_nulls`, plus `try_variant_set` / `try_variant_insert` / `try_variant_array_append`. Release note
"New VARIANT manipulation functions", November 19, 2026:
[Databricks platform release notes](https://docs.databricks.com/aws/en/release-notes/product/2026/november)
(read from the identical [Azure Databricks copy](https://learn.microsoft.com/en-us/azure/databricks/release-notes/product/2026/november),
because docs.databricks.com timed out on a permission prompt in the build session). Function reference:
[`variant_set`](https://learn.microsoft.com/en-us/azure/databricks/sql/language-manual/functions/variant_set),
[`variant_delete`](https://learn.microsoft.com/en-us/azure/databricks/sql/language-manual/functions/variant_delete),
[`variant_array_append`](https://learn.microsoft.com/en-us/azure/databricks/sql/language-manual/functions/variant_array_append),
[`variant_pick`](https://learn.microsoft.com/en-us/azure/databricks/sql/language-manual/functions/variant_pick).
Free Edition: runs on a serverless SQL warehouse, no cluster.

## What it does
Six catalog rows keep their attributes as one `VARIANT` (name, price object, allergens, tags, promo, supplier).
The nightly feed sends 10 small patches, each applied in place by [`patches.py`](patches.py) in one statement:

| SKU | Patch | Functions |
|---|---|---|
| OATMILK-64 | price 449 → 479, keep `price.was_cents` for the shelf tag, drop the expired promo | `variant_set` ×2, `variant_delete` |
| GRANOLA-12 | recipe change: append `peanuts` to allergens; tag at index = length appends | `variant_array_append`, `variant_set` |
| BREAD-WW | supplier contact leaves the catalog (a missing `$.promo` in the same call is ignored) | `variant_delete` |
| EGGS-LG-12 | malformed patch `$.price.cents.amount` (cents is a number): rejected, row kept, flagged | `try_variant_set` + `coalesce` |
| YOGURT-GRK | drop tag `[0]` (later tags shift left), fix the unit, create a missing `pack` object | `variant_delete`, `variant_set` ×2 |
| BANANA-LB | none | |

Then `variant_pick(attrs, '$.name', '$.price.cents', '$.allergens')` cuts the shelf-label payload, keeping parent
structure (`{"name":…, "price":{"cents":…}, "allergens":[…]}`; a product with no allergens key simply has none).
The same statement runs five examples from the function reference pages.

The local side is a pure-Python reference of the documented rules (path steps, create-if-missing, padding, shifting
deletes, type-mismatch errors, pick's parent-preserving selection), tested against every documented example.

**Must hold** in the cloud: every SKU's patched VARIANT, shelf label and rejected flag equal the local reference, and
all five documentation examples return their documented values.

## Why it matters
Before these functions a one-field change to a VARIANT meant `to_json` → string or STRUCT surgery → `parse_json`,
rewriting the whole value and risking type drift. Now each patch is one function on one path. `try_variant_set`
lets a bad patch be flagged rather than failing the nightly batch, and `variant_pick` gives downstream consumers
(shelf labels, the app) only the fields they need; here 402 of 950 bytes.

## How to run
```bash
python features/databricks/day-57-catalog-variant-patches/patches.py          # local reference, writes result.json
python features/databricks/day-57-catalog-variant-patches/patches.py --sql    # the Databricks SQL
pytest -q tests/test_day57_databricks_variant_functions.py                     # no credentials needed
bash features/databricks/day-57-catalog-variant-patches/cloud.sh               # GitHub Actions: DATABRICKS_HOST/TOKEN
```

## Cost
One statement on literals (nothing created) on the Free Edition serverless SQL warehouse: no charge.

## Result (local reference; the cloud run must match it)
| Measure | Value |
|---|---:|
| Patches applied / catalog rows | 10 / 6 |
| Rows changed | 4 |
| Malformed patches kept out by `try_variant_set` | 1 |
| Supplier contacts left in the catalog | 5 of 6 |
| Shelf-label bytes (`variant_pick`) vs full attributes | 402 vs 950 |

Status `built`: the workspace has refused compute since day 25 (see the daily report); `cloud.sh` records that as a
warning and will compare every row once the workspace runs statements again.
