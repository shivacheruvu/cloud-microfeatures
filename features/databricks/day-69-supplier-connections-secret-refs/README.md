# Day 69 · Databricks · Supplier connections that reference Unity Catalog secrets

**New platform feature:** **Unity Catalog secrets in Unity Catalog connections** (GA): a connection for Lakehouse
Federation, Lakeflow Connect, HTTP and more can take its password or token as a reference,
`{{secrets/<catalog>.<schema>.<secret>}}`, instead of a plaintext value. The connection owner needs `READ SECRET`;
callers need only `USE CONNECTION`, with no privilege on the secret. Values are read at run time, so rotating a secret
doesn't break or touch the connection. Announced in the
[Databricks release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december) on
**2026-12-07**. Reference: [Secrets in Unity Catalog: use secrets in connections](https://docs.databricks.com/aws/en/security/secrets/unity-catalog-secrets#use-secrets-in-connections).

## What it does
Yesterday (day 68) the supplier credentials moved into Unity Catalog secrets. Today the connections that use them
stop holding copies. Three grocery suppliers each get a secret and a connection:

| Supplier | Connection type | Credential option | Value in the connection |
|---|---|---|---|
| Dairy co-op order database | `POSTGRESQL` | `password` | `{{secrets/<catalog>.microfeatures_day69.dairy_coop_pg_password}}` |
| Bakery standing orders | `MYSQL` | `password` | `{{secrets/<catalog>.microfeatures_day69.bakery_mysql_password}}` |
| Produce distributor EDI gateway | `HTTP` | `bearer_token` | `{{secrets/<catalog>.microfeatures_day69.produce_dist_edi_token}}` |

[`supplier_connections.py`](supplier_connections.py) plays one scenario, the same code locally and in the cloud:

| Step | Expected |
|---|---|
| create 3 supplier secrets | 3 secrets in a scratch schema (random values, never printed) |
| create 3 connections with secret references | POSTGRESQL, MYSQL, HTTP accepted with a reference as the credential |
| connection metadata never carries a secret value | `GET` on each connection: none of the 3 values appears anywhere |
| rotate 3 secrets with no connection update | 3 `PATCH`es on secrets, **0** on connections; `updated_at` unchanged, still no value |
| delete connections and secrets | 3 + 3 deleted, schema dropped |

**Local:** an in-memory model of the documented rules. It also resolves a reference at use time, which shows the
rotated value is what a query would get with 0 connection updates (a plaintext connection needs 1 per rotation and
keeps the value in its own options).

**Cloud:** [`cloud.sh`](cloud.sh) runs the scenario against the Unity Catalog secrets and connections REST APIs
(`/api/2.1/unity-catalog/secrets`, `/api/2.1/unity-catalog/connections`). **No SQL warehouse or cluster is needed**, so
this day runs even while the workspace refuses compute. Hosts use the reserved `.example` domain, so nothing is ever
contacted. Every step's outcome must equal local. If the workspace doesn't allow connections (Free Edition limits),
the run records a warning and the feature stays verified locally. *Using* a connection (a federated query or
`http_request`) needs compute, so the run-time resolution is shown locally only.

## Why it matters
A plaintext password in a connection is a second copy of the secret: rotate the secret and the connection breaks
until someone edits it, and whoever owns the connection holds the value. With a reference there is one copy,
governed and rotated in Unity Catalog, and analysts get `USE CONNECTION` without ever seeing it.

## How to run
```bash
python features/databricks/day-69-supplier-connections-secret-refs/supplier_connections.py --local   # writes result.json
pytest -q tests/test_day69_databricks_connection_secret_refs.py
DATABRICKS_HOST=... DATABRICKS_TOKEN=... bash features/databricks/day-69-supplier-connections-secret-refs/cloud.sh
```

## Cost
About 30 REST calls, no compute: $0. Nothing is kept (connections, secrets and schema are deleted, also after a failure).

## Result (local)
5 of 5 steps ok: 3 secrets; 3 connections (HTTP, MYSQL, POSTGRESQL) created with secret references; 0 secret values
in any connection's metadata; 3 secrets rotated with 0 connection updates; everything deleted. At use time the
reference resolves to the current (rotated) value.

**Cloud (2026-12-14 UTC, merge of #214; again on #215): ran and matched on its first run** with no compute: 3
connections (HTTP, MYSQL, POSTGRESQL) accepted with secret references, no secret value in any connection's metadata,
3 secrets rotated with 0 connection updates, everything deleted, all equal to local. So connections can be created on
this Free Edition workspace.
