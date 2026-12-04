# Day 59 · Databricks · A statement-timeout guardrail per SQL warehouse, sized from query history

**New platform feature:** **warehouse-level statement timeouts** (`statement_timeout` on SQL warehouses), **generally
available** per the [Databricks platform release notes, November 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/november)
on **2026-11-20**: set with the `statement_timeout` field in the SQL warehouses API, the Databricks SDKs, Terraform or
Declarative Automation Bundles. Per the [warehouse behavior docs](https://docs.databricks.com/aws/en/compute/sql-warehouse/warehouse-behavior#statement-timeout)
the value is in seconds, 0 to 172,800 (2 days); 0 removes it; updating it restarts the warehouse; `SET
STATEMENT_TIMEOUT;` shows the value in effect; and **session takes precedence over warehouse, which takes precedence
over workspace**. Query-history columns checked against the `databricks-unity-catalog` skill
(`references/5-system-tables.md`, `system.query.history`).

## What it does
A warehouse-wide timeout is only useful if it is long enough for real work and short enough to stop runaways. One
portable SQL query ([`timeout_plan.py`](timeout_plan.py), `--sql` prints it) reads query history and picks a value
per warehouse:

```
timeout_s = clamp(ceil(3 x p95 of FINISHED runtimes, to whole minutes), 300, 7200)
```

then replays the window: runaway statements that would have been cut (any status), FINISHED statements that would have
been cut (the plan is wrong if this is not 0), and warehouse minutes saved. The fixture
([`data/query_history.csv`](data/query_history.csv), 85 statements over four weeks) has three grocery warehouses: the
nightly price-file `MERGE` on `wh_etl` (6-12 min), analysts on `wh_analysts` (one accidental cross join cancelled by
hand after 4 h 8 min, one basket self-join that failed after 95 min) and dashboards on `wh_dash` (one runaway tile, 25
min).

| warehouse | statements | p95 | longest | timeout | runaways cut | finished cut | minutes saved |
|---|---|---|---|---|---|---|---|
| wh_analysts | 26 | 219.8 s | 248.5 min | **660 s** | 2 | 0 | 321.5 |
| wh_dash | 31 | 8.4 s | 25.0 min | **300 s** (floor) | 1 | 0 | 20.0 |
| wh_etl | 28 | 700.7 s | 11.9 min | **2,160 s** | 0 | 0 | 0.0 |

## Why it matters
On Free Edition (and any paid workspace) a forgotten cross join keeps a warehouse busy for hours. Before this release
the timeout was a workspace setting or a per-session `SET STATEMENT_TIMEOUT`; now each warehouse can carry its own,
so the ETL warehouse can allow 36 minutes while the dashboard warehouse stops anything past 5.

## How to run
```bash
python features/databricks/day-59-statement-timeout-guardrail/timeout_plan.py     # local DuckDB, writes result.json
pytest -q tests/test_day59_databricks_statement_timeout.py
bash features/databricks/day-59-statement-timeout-guardrail/cloud.sh               # needs DATABRICKS_HOST/TOKEN
```
`cloud.sh` (GitHub Actions) is **read-only**: it lists every warehouse's `statement_timeout` from `GET
/api/2.0/sql/warehouses` (values only), runs the plan on the serverless SQL warehouse over the inlined fixture (must
equal DuckDB row for row), then over `system.query.history` for the last 30 days (counts only). To apply a value, the
warehouse owner sets `statement_timeout` (seconds) with the Update warehouse API, SDK, Terraform or a bundle; it
restarts the warehouse.

## Cost
One API list call and two short statements on the smallest serverless SQL warehouse (Free Edition: no charge).
Nothing is created or changed.

## Result
Local DuckDB: timeouts **660 / 300 / 2,160 s**, **3 runaway statements cut, 0 finished statements touched, 341.5
warehouse minutes saved** over four weeks. Same numbers from the pure-Python reference in the test.
