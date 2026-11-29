#!/usr/bin/env bash
# Cloud run (GitHub Actions): on Databricks Free Edition, create a scratch schema with a catalog_feed Delta table and a
# serverless Lakeflow pipeline (PREVIEW channel) whose streaming table catalog is fed by AUTO CDC ... APPLY AS DELETE
# WHEN ... SEQUENCE BY seq COLUMNS TO UPDATE updated_columns STORED AS SCD TYPE 1. Two rounds of change events are
# appended, one pipeline update runs after each, and every catalog cell must equal the local Python/DuckDB reference.
# An inactive workspace or an unavailable feature is a warning. Pipeline, workspace folder and schema are deleted on exit.
set -euo pipefail
python partial.py --databricks
