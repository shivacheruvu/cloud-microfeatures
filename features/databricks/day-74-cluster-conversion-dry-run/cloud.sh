#!/usr/bin/env bash
# Cloud run (GitHub Actions): on the workspace's serverless SQL warehouse (Statement Execution API), a small pos_sales
# table PARTITIONED BY (sale_date) gets ALTER TABLE ... REPLACE PARTITIONED BY WITH CLUSTER BY (store_id, sale_date)
# DRY RUN (Databricks platform release notes 2026-12-11). filesTotal must equal DESCRIBE DETAIL, filesRewrite must be
# every file, and the table must be unchanged; then the real conversion must leave the table clustered, unpartitioned
# and with every row. The scratch schema workspace.cmf_day74_convert is dropped at the end. Hostname and user name are
# never printed. A refused workspace is a warning.
set -euo pipefail
cd "$(dirname "$0")"
python conversion_plan.py --databricks
