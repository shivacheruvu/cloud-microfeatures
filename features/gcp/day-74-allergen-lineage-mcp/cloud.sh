#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): the data lineage remote MCP server (Knowledge Catalog, GA in the Google Cloud
# release notes 2026-12-17). Enables the Data Lineage API if needed (the MCP server comes with it), writes custom lineage
# for a recipe change (4 processes with one run and one lineage event each, 8 links) in us-central1 and the us
# multi-region, then talks JSON-RPC to https://datalineage.googleapis.com/mcp: tools/list, search_lineage over both
# locations and over us-central1 alone, list_runs with and without Mcp-Param-Region. Every answer must equal the local
# walk. Deletes the processes (with their runs and events) at the start and the end. Cost: lineage metadata only,
# about 30 API calls, $0. Project IDs, numbers and emails are never printed.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+/<email>/g'; }
if ! out=$(gcloud services enable datalineage.googleapis.com --project "$GCP_PROJECT_ID" 2>&1); then
  echo "::warning title=Google Cloud day 74::enabling the Data Lineage API failed: $(echo "$out" | redact | tail -1 | cut -c1-300)"
fi
GCP_PROJECT_NUMBER=$(gcloud projects describe "$GCP_PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true)
export GCP_PROJECT_NUMBER
python allergen_lineage_mcp.py --cloud 2>&1 | redact
