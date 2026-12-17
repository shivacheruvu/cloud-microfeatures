#!/usr/bin/env bash
# Cloud run (GitHub Actions): sends 560 synthetic grocery sales lines (week 49 control, week 50 test) to ai_top_drivers
# (GA, Databricks platform release notes 2026-12-11) on the workspace's serverless SQL warehouse through the Statement
# Execution API, and requires the top driver and the change of every contributor both sides list to equal the local
# run (drivers.py). Read-only: nothing is created. Compute refused, or the function refused, is a warning.
# Hostname, user names and IDs are never printed.
set -euo pipefail
cd "$(dirname "$0")"
python drivers.py --databricks
