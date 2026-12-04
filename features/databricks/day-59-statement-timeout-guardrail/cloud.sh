#!/usr/bin/env bash
# Cloud run (GitHub Actions): (1) the SQL warehouses API lists every warehouse's warehouse-level statement_timeout
# (GA, platform release notes 2026-11-20); values only are printed. (2) The timeout plan runs on the serverless SQL
# warehouse over the inlined 85-statement fixture and must equal the local DuckDB run row for row. (3) It then runs on
# system.query.history for the last 30 days and reports counts only. Read-only: no warehouse setting is changed and
# nothing is created. Hostname, users and warehouse IDs are never printed. A workspace that refuses compute is a warning.
set -euo pipefail
cd "$(dirname "$0")"
python timeout_plan.py --databricks
