#!/usr/bin/env bash
# Cloud run (GitHub Actions): on Databricks Free Edition, create a scratch schema with a pos_drops Delta table and a
# serverless Lakeflow pipeline (PREVIEW channel) with two streaming tables that use streaming_batch_id() (GA,
# Databricks platform release notes 2026-12-07): scans_dedup (SELECT DISTINCT per micro-batch) and drop_store_totals
# (GROUP BY streaming_batch_id(), store_id). Three drops are appended, one pipeline update runs after each, and both
# tables must equal the local Python/DuckDB state every time (batch IDs mapped to drops by rank). An inactive
# workspace or the function not being available is a warning. Pipeline, workspace folder and schema are deleted on exit.
set -euo pipefail
python pos_drops.py --databricks
