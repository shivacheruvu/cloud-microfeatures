#!/usr/bin/env bash
# Cloud run (GitHub Actions): on the workspace's serverless SQL warehouse (Statement Execution API), create
# workspace.cmf_day67_abac (a POS sales table and a store-manager view), two governed tags, column tags on the table
# and on the view, and three ABAC policies: a row filter on the base table and two column masks attached to the view
# (ABAC on views, GA, Databricks platform release notes 2026-12-08). Reads the per-store report through the view and
# through the base table as the job's own principal and requires both to equal the local run (policies.sql). Drops the
# policies, schema and governed tags on exit. Compute refused, or governed tags / policies refused, is a warning.
# Hostname, user names and IDs are never printed.
set -euo pipefail
cd "$(dirname "$0")"
python abac_view.py --databricks
