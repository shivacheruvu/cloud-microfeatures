#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): a Knowledge Catalog data product whose assets are entries in a custom entry
# group (data products with custom entry group entries as data assets, Google Cloud release notes 2026-12-10).
# Enables the Dataplex API if needed, creates an entry type, the custom entry group cmf-d70-grocery-feeds with 4 grocery
# feed entries, the data product cmf-d70-grocery-supplier-feeds and its 4 data assets, requires the listed assets and
# entries to equal the local plan, then deletes everything (and leftovers from an interrupted earlier run first).
# Cost: catalog metadata only, about 40 API calls; nothing is kept. Project IDs, numbers and emails are never printed.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+/<email>/g'; }
gcloud services enable dataplex.googleapis.com --project "$GCP_PROJECT_ID" 2>&1 | redact | tail -2 || true
GCP_PROJECT_NUMBER=$(gcloud projects describe "$GCP_PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true)
export GCP_PROJECT_NUMBER
python data_product.py --cloud 2>&1 | redact
