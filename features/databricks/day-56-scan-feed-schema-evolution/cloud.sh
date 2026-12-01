#!/usr/bin/env bash
# Cloud run (GitHub Actions): on Databricks Free Edition, create a scratch schema with a scan_feed Delta table and a
# serverless Lakeflow pipeline (PREVIEW channel, external metadata on) whose streaming table scans is SELECT * FROM
# STREAM(scan_feed). Round 1 lands 8 scans; evolve.sql then runs ALTER TABLE ... ADD COLUMN channel and ALTER COLUMN
# scan_id TYPE BIGINT on the source and the streaming table; round 2 lands 8 scans with 64-bit ids and a normal (not
# full-refresh) update must pick them up. Rows and column types must equal the local DuckDB reference.
# An inactive workspace or the Beta not enabled is a warning. Pipeline, workspace folder and schema are deleted on exit.
set -euo pipefail
python evolve.py --databricks
