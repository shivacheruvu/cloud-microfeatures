# Day 71 · Databricks · A store price-board service principal whose OAuth secret only opens SQL

**New platform feature:** **scoped OAuth secrets for service principals** (GA): when you create an OAuth secret for a
service principal you can bind it to API scopes (for example `sql`, `jobs`, `unity-catalog`, `clusters:read`).
A token minted from a scoped secret "can't exceed the secret's scopes"; a secret without scopes can still reach every
API the service principal may use. Scopes can't be changed later (create or clone a new secret instead). Announced in
the [Databricks release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december)
on **2026-12-07**. References: [OAuth M2M: scoped OAuth](https://docs.databricks.com/aws/en/dev-tools/auth/oauth-m2m)
and the [Service Principal Secret API](https://docs.databricks.com/api/authentication/v1/service-principal-secret)
(`scopes`, `lifetime`).

## What it does
Every store has a price board that reads shelf prices from a SQL warehouse. It signs in as one service principal with
OAuth M2M. With a scoped secret, a leaked price-board secret no longer opens jobs, clusters or anything else:

| Step | Request | Expected |
|---|---|---|
| 1 | SCIM: create service principal `microfeatures-day71-price-board` (workspace access) | created |
| 2 | secret with `scopes: ["sql"]`, `lifetime: "3600s"` | created |
| 3 | unscoped control secret, `lifetime: "3600s"` | created |
| 4 | `/oidc/v1/token`, scoped secret, `scope=sql` | token issued |
| 5 | the `sql` token lists jobs; the scoped secret asks for `scope=all-apis` | Jobs API refused either way |
| 6 | control secret, `scope=all-apis`, lists jobs | allowed (so step 5 is the scope, not an entitlement) |
| 7-8 | delete both secrets, then the service principal | nothing left |

`scoped_secret.py` runs the same scenario against an in-memory model of the documented rules (locally) and against the
workspace REST APIs (in GitHub Actions). The compared result is the 8 step outcomes. What the workspace answered in
detail (status codes for the `sql` token on Jobs and SQL warehouses, how the `all-apis` request was turned down, whether
the scopes are echoed on create) is reported in an annotation, not compared, because the docs don't fix those details.

## Why it matters
A kiosk or BI tool's secret sits on many machines. Binding it to `sql` makes the blast radius of a leak "can read what
the principal may read through SQL", not "can run and edit every job". It needs no extra service principal or group,
just one field when the secret is created.

## How to run
```bash
python features/databricks/day-71-price-board-scoped-secret/scoped_secret.py --local   # writes result.json
pytest -q tests/test_day71_databricks_scoped_sp_secret.py
```
The test also runs the REST client against a fake workspace server: request bodies (`scopes`, `lifetime`), the
client-credentials token request, masking of every secret and token value, cleanup of a leftover service principal
from an interrupted run, and a refused workspace (warning, nothing left behind).

`cloud.sh` (GitHub Actions) uses `$DATABRICKS_HOST` / `$DATABRICKS_TOKEN`. **No SQL warehouse or cluster is started**:
the only calls are SCIM, the secrets proxy, the token endpoint and two list calls. Secret and token values are masked
in the log with `::add-mask::` and never printed; secrets live one hour at most even if cleanup were interrupted. If the
workspace refuses service principals or scoped secrets (Free Edition limits, an auto-scoped PAT), the run warns and
deletes what it made.

## Cost
REST calls only (about 14 per run), no compute. $0.

## Result
Local: 8 of 8 steps `ok`. The `sql` token gets 200 on SQL warehouses and 403 on Jobs; the scoped secret asking for
`all-apis` is refused with `invalid_scope`; the unscoped control secret's `all-apis` token lists jobs (200); both
secrets and the service principal are deleted. Cloud result: see the day's report. Numbers in
[`result.json`](result.json).
