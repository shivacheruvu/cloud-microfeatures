#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): compact POS micro-batch parts into daily store files with Cloud Storage compose
# and deleteSourceObjects (Google Cloud release notes 2026-06-17) on a short-lived bucket with soft delete on (7 days):
# one day the old way (compose, then delete each part: the parts stay soft deleted), one day the new way (compose with
# deleteSourceObjects: parts hard deleted). Requires the 6 daily files to equal the local concatenation (size, CRC32C)
# and the soft-deleted objects to be exactly the 24 old-way parts. The bucket is deleted on exit, and leftovers from
# an interrupted earlier run are deleted first. Cost: 48 parts of ~150 bytes, ~90 API calls, ~4 KB soft-deleted.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/cmf-d63-[a-z0-9-]+/<bucket>/g' -e 's/[0-9]{6,}/<number>/g'; }
python compact_parts.py --cloud 2>&1 | redact
