#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): POS landing-zone retention with Cloud Storage's recursive folder delete
# (folders.deleteRecursive, Google Cloud release notes 2026-11-20) on a short-lived hierarchical-namespace bucket:
# upload 29 objects (7 days x 3 stores + _SUCCESS markers + the retention policy), check the folder tree, retire the 3
# expired days with one deleteRecursive call each, and require the remaining objects (name, size, MD5) and folders to
# equal the local plan (result.json). The bucket is deleted on exit (soft delete is off, so nothing lingers), and
# leftovers from an interrupted earlier run are deleted first. Cost: 29 tiny objects for a few seconds, ~50 API calls.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/cmf-d62-[a-z0-9-]+/<bucket>/g' -e 's/[0-9]{6,}/<number>/g'; }
python retire_folders.py --cloud 2>&1 | redact
