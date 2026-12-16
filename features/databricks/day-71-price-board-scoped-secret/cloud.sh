#!/usr/bin/env bash
# Cloud run (GitHub Actions): no SQL warehouse or cluster needed. Creates one service principal, one OAuth secret
# scoped to `sql` and one unscoped control secret (both with a 1-hour lifetime), mints tokens at /oidc/v1/token, makes
# two list calls (Jobs, SQL warehouses) with them, then deletes the secrets and the service principal. Secret and token
# values are masked in the log and never printed; the hostname and IDs are never printed. Every compared step's outcome
# must equal the local run.
set -euo pipefail
cd "$(dirname "$0")"
python scoped_secret.py --databricks
