#!/usr/bin/env bash
# Cloud run (GitHub Actions): no SQL warehouse or cluster needed. Creates a scratch schema, three Unity Catalog secrets
# and three Unity Catalog connections (POSTGRESQL, MYSQL, HTTP) whose credential option is a secret reference
# {{secrets/<catalog>.<schema>.<secret>}} (Unity Catalog secrets in connections, GA 2026-12-07). Checks that no
# connection's metadata carries a secret value and that rotating the secrets needs no connection update, then deletes
# everything. Every step's outcome must equal the local run. Values are random per run and never printed; the
# workspace hostname is never printed.
set -euo pipefail
cd "$(dirname "$0")"
python supplier_connections.py --databricks
