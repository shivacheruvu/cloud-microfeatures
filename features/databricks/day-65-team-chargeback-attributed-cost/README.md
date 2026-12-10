# Day 65 · Databricks · Charge the grocery analytics warehouse back to teams with system.billing.attributed_cost

**New platform feature:** **the attributed cost system table, `system.billing.attributed_cost`** (Beta): an estimate
of each SQL warehouse query's share of the warehouse's billed usage, in DBUs and list-price dollars, with the query's
`query_tags`, the user who ran it and the dashboard or job it came from. Announced in the
[Databricks platform release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december)
on **2026-12-08** ([reference: attributed cost system table](https://docs.databricks.com/aws/en/admin/system-tables/attributed-cost)).

## What it does
The grocery analytics SQL warehouse is shared by three teams: merchandising (promo lift, department sales),
supply chain (replenishment runs) and finance (margin). Each query carries a `team` query tag (as on day 22). The
question is who should pay for the warehouse.

**Local (no credentials):** [`attribution.py`](attribution.py) models the documented method on a synthetic morning
(2026-12-08 08:00-12:00, one 2X-Small cluster at 4 DBU/h, auto-stopped 10:30-11:00, 12 tagged queries):

1. for each hourly billing period, find the queries that ran in it;
2. split the period's billed DBUs over them in proportion to task execution time (a query spanning two periods gets
   a share of each);
3. cap each share at one cluster's usage over the query's duration;
4. leave time with no query running unattributed (it stays only in `system.billing.usage`).

It then fills DuckDB look-alikes of `system.billing.usage` and `system.billing.attributed_cost` (same struct and map
columns) and runs [`chargeback.sql`](chargeback.sql), adapted from the docs' "Full warehouse chargeback" example: each
team gets its attributed DBUs plus a share of the idle time in proportion to them, so the teams add up to the bill.
The same SQL text runs on Databricks.

**Cloud** ([`cloud.sh`](cloud.sh)): on the serverless SQL warehouse, run one tiny grocery query per team with
`query_tags` `team=<team>, feature=day65` (answers must equal local; their cost shows up in the table within about a
day), then read the real tables for the last 30 days: attributed DBUs must not exceed billed DBUs on any warehouse
(the documented guarantee), and `chargeback.sql` reports the split by team tag. Nothing is created. If the table
isn't readable (Beta, admin-only by default) or compute is refused, the run is a warning.

## Why it matters
Before this table, a shared warehouse was split by query count or wall time from `system.query.history`, which
ignores how hard each query worked and charges teams for idle time unevenly. Here, splitting the 14 DBU morning by
query count would give each team 4.67 DBU; by attributed usage, supply chain pays 6.36, finance 5.26 and
merchandising 2.38.

## How to run
```bash
python features/databricks/day-65-team-chargeback-attributed-cost/attribution.py     # local model, writes result.json
pytest -q tests/test_day65_databricks_attributed_cost.py
DATABRICKS_HOST=... DATABRICKS_TOKEN=... bash features/databricks/day-65-team-chargeback-attributed-cost/cloud.sh
```

## Cost
Cloud: 3 one-line queries on inlined `VALUES` plus 2 reads of system tables on the serverless warehouse: well under
0.1 DBU. Nothing to clean up. Local: free.

## Result (local model)
| Team | Queries | Attributed DBU | Charged DBU (idle spread by share) | By query count |
|---|---|---|---|---|
| supply_chain | 4 | 1.854 | **6.362** | 4.667 |
| finance | 4 | 1.532 | **5.257** | 4.667 |
| merchandising | 4 | 0.694 | **2.381** | 4.667 |
| **Total** | 12 | 4.081 of 14.0 billed (29%) | **14.0** | 14.0 |

9.92 DBU of the morning was the warehouse up with nothing running, so it stays unattributed. 5 queries hit the
one-cluster cap, among them merchandising's heavy 3-minute q06 (3,600 task-seconds), which is why merchandising pays
the least. (Prices: the cloud table carries list-price dollars; at an illustrative $0.70/DBU the morning is $9.80.)

**Cloud:** `built`. The workspace has refused all SQL compute since late October ("The request could not be
processed by the warehouse"); this day will record a warning until it's back.
