#!/usr/bin/env bash
# Cloud run (GitHub Actions): the storage-housekeeping SQL runs on the workspace's serverless SQL warehouse (Statement
# Execution API). (1) Over the inlined 8-table fixture it must equal the local DuckDB run row for row. (2) It then runs
# on system.storage.table_metrics_history (GA, platform release notes 2026-11-25) for the last 14 days and reports
# counts only. Read-only: nothing is created. Hostname, user and table names are never printed. A refused workspace
# or an unreadable system schema is a warning.
set -euo pipefail
python storage_report.py --databricks
