#!/usr/bin/env bash
# Cloud run (GitHub Actions): no SQL warehouse or cluster needed. Creates a scratch schema, one Unity Catalog secret (the
# loyalty partner's OAuth client secret) and one Unity Catalog connection of TYPE JDBC configured for OAuth M2M
# (client_id, token_endpoint, oauth_scope, oauth_credential_exchange_method, jdbc_token_parameter_name; client_secret as
# a {{secrets/...}} reference; PostgreSQL driver as a Maven coordinate). Checks that endpoint and scope are kept, no
# secret value is in the connection's metadata and rotating the secret needs no connection update, then deletes
# everything. Every step's outcome must equal the local run. The value is random per run and never printed; the
# workspace hostname is never printed.
set -euo pipefail
cd "$(dirname "$0")"
python loyalty_jdbc_oauth.py --databricks
