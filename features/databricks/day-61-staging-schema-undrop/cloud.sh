#!/usr/bin/env bash
# Cloud run (GitHub Actions): on the workspace's serverless SQL warehouse (Statement Execution API), create the
# grocery staging schema with two tables, DROP SCHEMA ... CASCADE, recover it by ID with UNDROP SCHEMA (GA in the
# Databricks platform release notes 2026-12-03), then its tables with UNDROP TABLE, and require the snapshots before
# and after, the schema ID and comment, and the table IDs to equal the local reference. The schema is dropped on exit.
# Hostname, user name and IDs are never printed. A refused workspace is a warning.
set -euo pipefail
python undrop_schema.py --databricks
