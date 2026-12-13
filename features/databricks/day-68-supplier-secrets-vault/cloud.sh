#!/usr/bin/env bash
# Cloud run (GitHub Actions): no SQL warehouse or cluster needed. Creates a scratch schema through the Unity Catalog
# REST API and plays the supplier-credentials scenario against the Unity Catalog secrets API: 150 secrets in one schema
# (past the old limit of 100; now 1,000 per schema, 10,000 per metastore, 2026-11-02), paged listing without values,
# a value read back and compared by SHA-256, 30 rotations, a refused duplicate, and deletion of everything. Every step's
# outcome must equal the local run. Values are random per run and never printed; the workspace hostname is never printed.
set -euo pipefail
cd "$(dirname "$0")"
python secrets_vault.py --databricks
