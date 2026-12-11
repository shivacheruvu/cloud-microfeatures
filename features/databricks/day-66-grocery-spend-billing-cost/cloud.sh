#!/usr/bin/env bash
# Cloud run (GitHub Actions): on the workspace's serverless SQL warehouse (Statement Execution API), read
# system.billing.cost (Beta, Databricks platform release notes 2026-12-04) for the last 60 days: list vs effective
# cost per month (add-ons and corrections included), effective cost per team tag (joined to system.billing.usage), and
# a check that every discounted row follows effective = list x (1 - Promotional) x (1 - Contractual). Read-only:
# nothing is created. Hostname, user names and IDs are never printed. A refused workspace, or the table not readable
# (Beta, account-admin preview, admin-only by default), is a warning.
set -euo pipefail
cd "$(dirname "$0")"
python billing_cost.py --databricks
