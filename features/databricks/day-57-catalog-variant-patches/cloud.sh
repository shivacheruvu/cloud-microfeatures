#!/usr/bin/env bash
# Cloud run (GitHub Actions): one statement on the workspace's serverless SQL warehouse (Statement Execution API)
# applies 10 nightly patches to 6 VARIANT catalog rows with variant_set, try_variant_set, variant_delete and
# variant_array_append (Databricks SQL, platform release notes 2026-11-19), cuts shelf labels with variant_pick, and
# runs five documentation examples. Every row must equal the local reference. Read-only: the rows are inlined,
# nothing is created. Hostname and user name are never printed. A refused workspace is a warning.
set -euo pipefail
python patches.py --databricks
