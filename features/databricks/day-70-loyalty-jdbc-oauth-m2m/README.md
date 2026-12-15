# Day 70 · Databricks · A loyalty-partner JDBC connection that signs in with OAuth M2M

**New platform feature:** **OAuth machine-to-machine (M2M) authentication for JDBC Unity Catalog connections** (GA): a
`TYPE JDBC` connection can hold an OAuth client (`client_id`, `client_secret`, `token_endpoint`, `oauth_scope`) instead
of a database password. At query time Unity Catalog exchanges the client credentials for a short-lived access token
and passes **only the token** to the JDBC driver, under the property named by `jdbc_token_parameter_name`. Announced in
the [Databricks release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december)
on **2026-12-02**. Reference: [JDBC connection: authentication methods](https://docs.databricks.com/aws/en/connect/jdbc-connection#authentication-methods).

## What it does
The grocery chain reads member points from a coalition loyalty partner's PostgreSQL warehouse. The partner hands out
an OAuth client, not a database password. One connection holds the whole sign-in, with the client secret kept as a
Unity Catalog secret reference (day 69's feature):

| Option | Value |
|---|---|
| `url` | `jdbc:postgresql://points.loyalty-partner.example:5432/points` |
| `client_id` | `grocery-chain-reader` |
| `client_secret` | `{{secrets/<catalog>.microfeatures_day70.loyalty_partner_client_secret}}` |
| `token_endpoint` | `https://auth.loyalty-partner.example/oauth2/token` |
| `oauth_scope` | `points.read members.read` |
| `oauth_credential_exchange_method` | `header_and_body` (default; also `body_only`, `header_only`) |
| `jdbc_token_parameter_name` | `password` (the PostgreSQL driver takes the token as the password) |
| `externalOptionsAllowList` | `dbtable,query,fetchsize` |
| `environment_settings.java_dependencies` | `org.postgresql:postgresql:42.7.4` (Maven, no volume upload) |

[`loyalty_jdbc_oauth.py`](loyalty_jdbc_oauth.py) plays one scenario, the same code locally and in the cloud:

| Step | Expected |
|---|---|
| store the partner's OAuth client secret | 1 Unity Catalog secret in a scratch schema (random value, never printed) |
| create a JDBC connection with OAuth M2M options | `TYPE JDBC` accepted with the options above |
| no secret value in the connection's metadata | `GET` on the connection: the value appears nowhere |
| rotate the client secret with no connection update | 1 `PATCH` on the secret, **0** on the connection |
| delete connection and secret | both deleted, schema dropped |

**Local token exchange** (what Unity Catalog does when a query uses the connection), against a real OAuth
client-credentials endpoint started on 127.0.0.1:

| Check | Result |
|---|---|
| what the driver receives | `url`, `password` = an issued access token, the query's `dbtable`/`fetchsize`; never the client secret |
| token exchanges for 2 queries within the token lifetime | **1** (cached) |
| after the 300 s token expires | **2** (a new token) |
| query-time `url`, `password`, `sessionInitStatement` | all refused (`url` never, the others are not on the allowlist / already set) |
| the three exchange methods | client auth sent in header+body / body / header; all 200 |
| partner rotates the secret | old secret 401 at once; new secret works after 1 secret update, 0 connection updates |
| scope outside the grant (`points.write`) | 400 `invalid_scope` |

**Cloud:** [`cloud.sh`](cloud.sh) runs the scenario against the Unity Catalog secrets and connections REST APIs. **No
SQL warehouse or cluster is needed**, so it runs while the workspace refuses compute. Hosts use the reserved `.example`
domain, so nothing is contacted. Every step's outcome must equal local. If the workspace refuses `TYPE JDBC`
connections (JDBC is in Public Preview on some runtimes, and Free Edition may limit it), the run records a warning with
the redacted error and the feature stays verified locally. *Querying* through the connection needs compute and a real
partner, so the token exchange is shown locally only.

## Why it matters
A database password shared with a partner is long-lived, hard to scope and painful to rotate. With OAuth M2M the
partner grants a scoped client, tokens expire in minutes, revoking the client cuts access everywhere, and the driver
(and anyone reading the connection) never sees the client secret.

## How to run
```bash
python features/databricks/day-70-loyalty-jdbc-oauth-m2m/loyalty_jdbc_oauth.py --local   # writes result.json
pytest -q tests/test_day70_databricks_jdbc_oauth_m2m.py
DATABRICKS_HOST=... DATABRICKS_TOKEN=... bash features/databricks/day-70-loyalty-jdbc-oauth-m2m/cloud.sh
```

## Cost
About 12 REST calls, no compute: $0. Nothing is kept (connection, secret and schema are deleted, also after a failure).

## Result (local)
5 of 5 steps ok. Locally the driver gets only an access token (1 exchange for 2 queries, a fresh one after expiry),
query-time `url`/`password`/`sessionInitStatement` are refused, all three exchange methods work, and a rotation needs 0
connection updates while the old secret stops working at once.

**Cloud (2026-12-15 UTC, merge of #218): the workspace accepted the `TYPE JDBC` connection with OAuth M2M options**
and the secret reference (no compute). The run still failed on one check: `GET` did not return `token_endpoint` and
`oauth_scope` verbatim, which the local model assumed and the docs don't specify. **Fixed forward** (follow-up PR):
that check became a report. The run now prints, per option name only, whether `GET` returned it `same`, `changed` or
`hidden`, and the compared steps are: secret stored, connection created, no secret value in metadata, rotation with 0
connection updates, all deleted.

**Cloud after the fix (merge of #220): ran and matched.** All 5 steps were equal to local. `GET` returned only
`client_secret` (the `{{secrets/...}}` reference, not the value) and `externalOptionsAllowList`. `url`, `client_id`,
`token_endpoint`, `oauth_scope`, `oauth_credential_exchange_method` and `jdbc_token_parameter_name` were hidden.
