# Day 66 · Databricks · Grocery platform spend in dollars after discounts, from system.billing.cost

**New platform feature:** **the cost system table `system.billing.cost`** (Beta): the precomputed US-dollar cost of
every usage record, with add-on charges as their own rows, the discounts applied (`applicable_discounts`:
Promotional, then Contractual) and `effective_cost` after them. Corrections are new `RETRACTION` / `RESTATEMENT`
rows, never overwrites. Announced in the
[Databricks platform release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december)
on **2026-12-04**. Reference: [Cost system table](https://docs.databricks.com/aws/en/admin/system-tables/cost).

## What it does
Yesterday's feature split one warehouse's DBUs between teams (`system.billing.attributed_cost`). This one answers the
next question finance asks: **what did the grocery analytics platform cost, in dollars, per month and per team,
after our discounts?** Three read-only queries ([`cost_report.sql`](cost_report.sql), from
[`billing_cost.py`](billing_cost.py)):

| Query | What it reads |
|---|---|
| per month | `SUM(list_cost)`, `SUM(effective_cost)`, add-ons, and what "ORIGINAL rows only" would say |
| per team tag | cost joined to `system.billing.usage` on `related_usage_record_id = record_id`, grouped by `custom_tags['team']` |
| discount check | explodes `applicable_discounts`; every row must satisfy effective = list x (1 - Promotional) x (1 - Contractual), and counts how many would break if discounts were added instead |

**Local:** DuckDB look-alikes of `system.billing.usage` and `system.billing.cost` (Oct-Nov 2026, 10 usage records of
3 teams' grocery workloads on serverless SQL, jobs and model serving, 18 cost rows) with three planted traps: a 20%
promotional discount in October on top of a 10% contract (28% off, not 30%), an enhanced-security add-on on job
usage, and one jobs record restated from 50 to 44 DBUs. The same SQL runs in DuckDB, and plain Python recomputes every
number from the rows.

**Cloud:** [`cloud.sh`](cloud.sh) runs the three queries on the workspace's serverless SQL warehouse for the last 60
days and fails only if the documented discount math doesn't hold. Compute refused, or the table not readable, is a
warning.

## Why it matters
Before this table, dollars meant joining `system.billing.usage` to `system.billing.list_prices` yourself: list price
only, no discounts, no add-ons, and corrections to net out by hand. `system.billing.cost` gives the number finance
recognises. The traps are real: filter on `record_type = 'ORIGINAL'` and November over-counts; add the two discounts
and 7 of 18 rows come out wrong.

## How to run
```bash
python features/databricks/day-66-grocery-spend-billing-cost/billing_cost.py      # local DuckDB run, writes result.json
pytest -q tests/test_day66_databricks_billing_cost.py
DATABRICKS_HOST=... DATABRICKS_TOKEN=... bash features/databricks/day-66-grocery-spend-billing-cost/cloud.sh
```
Needs: the **Cost System Table** preview turned on by an account admin (account console, Previews), and read access to
`system.billing` (admin by default). Not stated for Free Edition; cost rows cover usage from 2026-01-01 and leave out
credits, support, taxes and commitment amortization, so totals won't match an invoice.

## Cost
Three small reads of system tables on the smallest serverless SQL warehouse: well under one minute of warehouse time
(cents at list price). Nothing is created.

## Result (local: DuckDB and plain Python agree)
| Month | List | Effective | of which add-ons | "ORIGINAL rows only" |
|---|---|---|---|---|
| 2026-10 | $58.59 | **$42.18** (promo + contract) | $2.87 | $42.18 |
| 2026-11 | $63.95 | **$57.55** (contract only) | $3.50 | $59.72 (over by **$2.17**: the restatement missed) |

| Team | List | Effective |
|---|---|---|
| supply_chain | $60.38 | $48.83 |
| merchandising | $38.36 | $31.00 |
| finance | $23.80 | $19.91 |

Two months: $122.54 at list, **$99.73** effective, $22.81 saved. Compounding discount math holds on all 18 rows;
adding the discounts instead would be wrong on 7 (every October row).

**Cloud:** not run yet: the Databricks workspace has refused compute since day 25 (see the daily report).
