#!/usr/bin/env bash
# Cloud run (GitHub Actions): on the workspace's serverless SQL warehouse (Statement Execution API), run one small
# grocery query per team tagged team=<merchandising|supply_chain|finance> (their cost lands in the table within about
# a day), then read system.billing.attributed_cost (Beta, Databricks platform release notes 2026-12-08) for the last
# 30 days: attributed DBUs must not exceed billed DBUs per warehouse, and chargeback.sql splits the bill by team tag.
# Nothing is created. Hostname, user names and warehouse IDs are never printed. A refused workspace, or the table not
# readable (Beta, admin-only by default), is a warning.
set -euo pipefail
cd "$(dirname "$0")"
python attribution.py --databricks
