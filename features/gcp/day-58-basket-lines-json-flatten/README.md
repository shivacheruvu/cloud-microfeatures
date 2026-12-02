# Day 58 · Google Cloud · Basket lines at any nesting depth with JSON_FLATTEN

**New platform feature:** **`JSON_FLATTEN`** in GoogleSQL for BigQuery (GA, **2026-11-11**): takes a `JSON` value
and returns an `ARRAY<JSON>` of every non-array value that is directly in it or inside consecutively nested arrays.
Objects are kept whole, JSON nulls are kept, a single non-array value comes back as a one-element array, SQL `NULL`
stays `NULL`. Listed in the [BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes)
(November 11, 2026). The release-notes page itself timed out on a permission prompt in the build session, so the
date comes from a [summary of BigQuery's November 5-13 release notes](https://ecclesieagazzi.com/insights/bigquery-november-2026-update.html),
and the signature and examples from the GoogleSQL reference
([`json_functions.md#json_flatten`](https://github.com/google/googlesql/blob/master/docs/json_functions.md#json_flatten);
BigQuery copy: [JSON functions](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/json_functions)).

## What it does
Eight online orders arrive from three versions of the shopping app, and each nests its line items differently:

| Order | How `lines` arrives |
|---|---|
| a101 | flat list (app 6.x) |
| a102 | list of bags, each a list of lines (app 7.x) |
| a103 | bags inside a cold / ambient split: up to three levels deep, mixed with bare lines |
| a104 | a bundle *object* that carries its own nested `items` list, next to a bag |
| a105 | removed items sent as `null`, at two depths |
| a106 | a one-item order sends `lines` as a single object, not a list |
| a107 / a108 | empty cart / `lines` never written |

[`basket_lines.py`](basket_lines.py) builds one BigQuery query (orders inlined, nothing created):

```sql
JSON_FLATTEN(JSON_QUERY(j, '$.lines')) AS elems          -- one ARRAY<JSON>, whatever the depth
... UNNEST(elems) AS e WHERE JSON_TYPE(e) = 'object'      -- drop the JSON nulls JSON_FLATTEN keeps
SUM(INT64(e.qty) * INT64(e.price_cents))                  -- basket total
```

and the same with `JSON_QUERY_ARRAY(j, '$.lines')` (one level: what a query could do without recursion or a
JavaScript UDF) as the baseline. It also runs the documentation example `JSON_FLATTEN(JSON '[[[1, 2], 3], {"a": 4},
true]')`. A Python reference flatten written from the documented rules gives the local answer.

**Must hold** (else the cloud run fails): every order's SKUs (in order), line total, number of flattened elements and
one-level baseline equal the local run, and the docs example returns `[1, 2, 3, {"a": 4}, true]`.

## Why it matters
App payloads change shape between releases. Before `JSON_FLATTEN`, reading lines at unknown depth meant one
`JSON_QUERY_ARRAY` per level, a recursive CTE, or a JavaScript UDF; a fixed one-level query silently drops the deeper
lines and under-reports the basket. Here it would have missed 9 of 15 lines, about half the money. Because objects are
kept whole, a bundle with its own `items` array stays one priced line instead of exploding into its components.

## How to run
```bash
python features/gcp/day-58-basket-lines-json-flatten/basket_lines.py         # local reference, writes result.json
python features/gcp/day-58-basket-lines-json-flatten/basket_lines.py --sql   # the BigQuery SQL
pytest -q tests/test_day58_gcp_json_flatten.py                                # no credentials needed
bash features/gcp/day-58-basket-lines-json-flatten/cloud.sh                   # GitHub Actions: GCP_PROJECT_ID
```

## Cost
One on-demand query over inlined literals, billed at the 10 MiB minimum: about $0.00006. Nothing is created.

## Result
**Cloud run (2026-12-01, PR #183 merge): passed on the first run.** BigQuery's `JSON_FLATTEN` matched the local
reference for all 8 orders (SKUs in order, totals, element counts, baseline) and the documentation example returned
`[1,2,3,{"a":4},true]`.

| Measure | JSON_FLATTEN | One level (`JSON_QUERY_ARRAY`) |
|---|---:|---:|
| Basket lines found (8 orders) | **15** | 6 |
| Basket total | **$93.66** | $47.13 |
| Orders read completely | 8/8 | 3/8 (two of them empty) |

Per order: a102 0 → 3 lines, a103 1 → 4, a104 1 → 2 (the bundle counts once at $12.99), a105 1 → 2 (two JSON nulls
kept by `JSON_FLATTEN`, dropped with `JSON_TYPE`), a106 0 → 1 (a lone object becomes a one-element array).
