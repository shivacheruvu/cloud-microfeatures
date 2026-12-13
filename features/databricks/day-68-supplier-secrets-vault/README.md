# Day 68 · Databricks · Supplier credentials for 30 stores in one Unity Catalog schema

**New platform feature:** **Higher limits and BROWSE for Unity Catalog secrets**: a schema can now hold up to
**1,000** Unity Catalog secrets and a metastore up to **10,000** (up from 100 and 1,000), and `BROWSE` on a catalog now
covers secrets (discover them and their metadata without reading values). Announced in the
[Databricks release notes, November 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/november) on
**2026-11-02**. Reference: [Secrets in Unity Catalog](https://docs.databricks.com/aws/en/security/secrets/unity-catalog-secrets).

## What it does
Each of 30 stores has five supplier credentials (dairy co-op SFTP, produce distributor EDI key, bakery portal, Open
Food Facts write token, POS vendor portal): **150 secrets**. Under the old limit they needed two schemas and a naming
convention to find them; now they fit in one schema, governed like any other Unity Catalog object.
[`secrets_vault.py`](secrets_vault.py) plays one scenario, the same code locally and in the cloud:

| Step | Expected |
|---|---|
| create 150 secrets in one schema | all 150 accepted (**50 past the old limit of 100**) |
| list in pages of 100 | 150 names and comments, **no values** in the listing |
| read one value | only with `include_value=true`; compared by SHA-256, never printed |
| rotate the produce-distributor secrets | 30 `PATCH ...?update_mask=*`, new value read back |
| duplicate name | refused |
| delete all | 150 deleted, schema empty, then dropped |

**Local:** an in-memory model of the documented rules (unique names, 1,000 per schema, values only on request, paged
listing). Against the old limit of 100 the same creates stop at 100: 50 refused, only 20 of 30 stores fully covered.

**Cloud:** [`cloud.sh`](cloud.sh) runs the scenario against the Unity Catalog REST API (`/api/2.1/unity-catalog/secrets`)
in a scratch schema of the workspace's default catalog. **No SQL warehouse or cluster is needed**, so this day can run
even while the workspace refuses compute. Every step's outcome must equal local; values are random per run and never
printed. If the secrets API isn't available in the workspace, the run records a warning and the feature stays
verified locally. `BROWSE` isn't exercised: checking it needs a second principal, and the run only has one token.

## Why it matters
Supplier credentials were the last thing the grocery pipelines kept outside Unity Catalog (workspace secret scopes
sit outside Unity Catalog grants and governed tags). With 1,000 per schema, one schema per domain is enough for every store.

## How to run
```bash
python features/databricks/day-68-supplier-secrets-vault/secrets_vault.py --local   # writes result.json
pytest -q tests/test_day68_databricks_uc_secrets.py
DATABRICKS_HOST=... DATABRICKS_TOKEN=... bash features/databricks/day-68-supplier-secrets-vault/cloud.sh
```

## Cost
About 500 REST calls, no compute: $0. Nothing is kept (secrets and schema are deleted, also after a failure).

## Result (local)
6 of 6 steps ok: 150 secrets in one schema (50 past the old limit), listed in 2 pages of up to 100 without values,
1 value verified by hash, 30 rotated, duplicate refused, 150 deleted. Old limit: 100 created, 50 refused, 20 of 30
stores covered.

**Cloud (2026-12-13, merge of #212): ran and matched on its first run**, with no compute: 150 secrets in one schema
(50 past the old limit), listed in 2 pages without values, a value read back and matched by hash, 30 rotated, the
duplicate refused and everything deleted, all equal to local.
