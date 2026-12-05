#!/usr/bin/env bash
# Cloud run (GitHub Actions): one statement on the workspace's serverless SQL warehouse (Statement Execution API)
# applies 15 supplier feed items to 6 VARIANT catalog rows with try_variant_insert (VARIANT manipulation functions,
# platform release notes 2026-11-19), counts the conflicts, and runs seven documentation examples of variant_insert /
# try_variant_insert. Every row must equal the local reference. Read-only: the rows are inlined, nothing is created.
# Hostname and user name are never printed. A refused workspace is a warning.
set -euo pipefail
python enrich.py --databricks
