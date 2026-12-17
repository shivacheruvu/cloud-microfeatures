#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): multi-region lineage search (searchLineageStreaming, Data Lineage API, GA in the
# Knowledge Catalog release notes 2026-12-11). Enables the Data Lineage API if needed, writes custom lineage for a
# supplier-lot recall (4 processes with one run and one lineage event each, 9 links) in us-east1, us-central1 and the us
# multi-region, then runs three searches (recall downstream over all three locations, the same over us-central1 only,
# NYC sales upstream) and requires each to return exactly the links of the local breadth-first walk. Deletes the
# processes (with their runs and events) at the start and the end. Cost: lineage metadata only, about 25 API calls, $0.
# Project IDs, numbers and emails are never printed.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+/<email>/g'; }
if ! out=$(gcloud services enable datalineage.googleapis.com --project "$GCP_PROJECT_ID" 2>&1); then
  echo "::warning title=Google Cloud day 73::enabling the Data Lineage API failed: $(echo "$out" | redact | tail -1 | cut -c1-300)"
fi
GCP_PROJECT_NUMBER=$(gcloud projects describe "$GCP_PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true)
export GCP_PROJECT_NUMBER
python recall_lineage.py --cloud 2>&1 | redact
