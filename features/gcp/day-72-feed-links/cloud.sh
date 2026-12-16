#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): a custom directed entry link type in Knowledge Catalog (entry link types and
# entry links, GA 2026-11-30). Enables the Dataplex API if needed, creates two entry types, the custom entry group
# cmf-d72-grocery-catalog with 4 feed and 2 report entries, the link type cmf-d72-feeds-into (sources: feeds only) and 4
# links; reads the links back and requires them and the upstream walk to equal the local plan; tries the two links the
# rules turn away (reported); deletes the link type (reports whether its links went with it) and then everything else.
# Cost: catalog metadata only, about 40 API calls; nothing is kept. Project IDs, numbers and emails are never printed.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+/<email>/g'; }
gcloud services enable dataplex.googleapis.com --project "$GCP_PROJECT_ID" 2>&1 | redact | tail -2 || true
GCP_PROJECT_NUMBER=$(gcloud projects describe "$GCP_PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true)
export GCP_PROJECT_NUMBER
python feed_links.py --cloud 2>&1 | redact
