#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): archive closed POS store-days into Nearline with `gcloud storage rsync
# --storage-class` (Google Cloud CLI 595.0.0, 2026-12-08) on a short-lived Standard bucket (soft delete off): night 1
# syncs 12 closed files (and once more with plain rsync for comparison), night 2 syncs again after 2026-12-05 closes.
# Requires all 15 archive objects to be NEARLINE with the local MD5, the 12 night-1 objects untouched on night 2, and
# plain rsync to have landed 12 STANDARD objects. If the runner's gcloud predates the flag it warns and skips. The
# bucket is deleted on exit (leftovers of an interrupted run first). Cost: 27 objects of ~250 bytes, ~40 operations.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/cmf-d65-[a-z0-9-]+/<bucket>/g' -e 's/[0-9]{6,}/<number>/g'; }
python archive_sync.py --cloud 2>&1 | redact
