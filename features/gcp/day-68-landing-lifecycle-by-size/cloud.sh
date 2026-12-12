#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): lifecycle rules by object size with the Cloud Storage lifecycle conditions
# sizeAboveBytes / sizeBelowBytes (Cloud Storage release notes 2026-07-20) on a short-lived Standard bucket (soft
# delete off): upload 21 landing objects (scan exports, Open Food Facts snapshots, product photos), set the three rules
# in lifecycle.json, and require the stored rules, the object sizes / MD5s and each rule's selection to equal local.
# Also checks two documented limits are refused. Lifecycle actions need age >= 1 day, so nothing is acted on during
# the run. The bucket is deleted on exit (leftovers of an interrupted run first). Cost: ~1.4 MB for seconds, ~60 calls.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/cmf-d68-[a-z0-9-]+/<bucket>/g' -e 's/[0-9]{6,}/<number>/g'; }
python lifecycle_by_size.py --cloud 2>&1 | redact
