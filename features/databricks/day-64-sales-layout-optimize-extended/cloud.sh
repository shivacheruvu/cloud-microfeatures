#!/usr/bin/env bash
# Cloud run (GitHub Actions): on the workspace's serverless SQL warehouse (Statement Execution API), OPTIMIZE ... EXTENDED
# (Beta, Databricks platform release notes 2026-12-07) picks clustering keys for a 720-row grocery sales table after a
# 12-query analyst workload runs against it. Every workload answer must equal the local one; the key selection (or the
# documented skip reason) is compared with the local file-pruning model's pick. The scratch schema
# workspace.cmf_day64_layout is dropped at the end. Hostname and user name are never printed. A refused workspace or
# the Beta switched off on the Previews page is a warning.
set -euo pipefail
cd "$(dirname "$0")"
python layout_pick.py --databricks
