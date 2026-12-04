#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): the Databricks SQL file (Delta DDL + a basket-KPI query full of Spark functions)
# goes to the BigQuery Migration Service as an interactive SparkSQL translation workflow (Databricks and Spark SQL
# translation, Preview, 2026-11-24). The workflow is polled and then deleted. The translated GoogleSQL DDL creates the
# table in a short-lived dataset, the fixture rows are inserted, the translated query runs, and its rows must equal the
# local Databricks-semantics reference. The dataset is deleted on exit (tables also expire after an hour). The first
# run enables the Migration API (free; translation itself is free). Errors are annotations with the project ID and long
# numbers redacted (logs are public).
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
DIR=$(mktemp -d)
DS="mf_day60_$(date +%s)"
FQ="${GCP_PROJECT_ID}.${DS}"
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' | tail -c 900; }
cleanup() { bq --quiet rm -r -f -d "${GCP_PROJECT_ID}:${DS}" >/dev/null 2>&1 || true; rm -rf "$DIR"; }
trap cleanup EXIT

if [ -z "$(gcloud services list --enabled --filter='config.name=bigquerymigration.googleapis.com' --format='value(config.name)' 2>/dev/null)" ]; then
  if gcloud services enable bigquerymigration.googleapis.com --quiet >/dev/null 2>"$DIR/err"; then
    echo "::notice title=Google Cloud day 60::enabled the BigQuery Migration API (bigquerymigration.googleapis.com)"
    sleep 30
  else
    echo "::error title=Could not enable the BigQuery Migration API::$(tail -c 600 "$DIR/err" | redact)"; exit 1
  fi
fi

ACCESS_TOKEN=$(gcloud auth print-access-token 2>/dev/null) || { echo "::error title=No access token::gcloud auth print-access-token failed"; exit 1; }
export ACCESS_TOKEN
python translate_check.py --translate "$DIR/wf.json" || exit 1
python translate_check.py --extract "$DIR/wf.json" "$DIR" "$FQ" || exit 1

bq_run() {  # $1 = SQL file, $2 = title for errors; SQL goes in on stdin (a leading "--" would be read as a flag)
  for wait in 10 30 0; do
    if bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 \
         --max_rows=100 < "$1" >"$DIR/out.json" 2>"$DIR/err"; then return 0; fi
    if [ "$wait" = 0 ] || ! grep -qiE "internal error|transient|backendError" "$DIR/out.json" "$DIR/err"; then break; fi
    echo "::warning title=BigQuery transient error::retrying in ${wait}s"; sleep "$wait"
  done
  echo "::error title=$2::$( (tail -c 600 "$DIR/err"; tail -c 600 "$DIR/out.json") | redact)"
  return 1
}

if ! bq --quiet --location=US mk -d --default_table_expiration 3600 "${GCP_PROJECT_ID}:${DS}" > "$DIR/err" 2>&1; then
  echo "::error title=Create dataset failed::$(redact < "$DIR/err")"; exit 1
fi
bq_run "$DIR/ddl.sql" "Translated DDL failed in BigQuery" || exit 1
python translate_check.py --insert "$FQ" > "$DIR/insert.sql"
bq_run "$DIR/insert.sql" "Inserting the fixture rows failed" || exit 1
bq_run "$DIR/query.sql" "Translated query failed in BigQuery" || exit 1
python translate_check.py --compare "$DIR/out.json" "$DIR/wf.json"
