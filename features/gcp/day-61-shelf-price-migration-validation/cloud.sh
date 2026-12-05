#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): the BigQuery Migration Service validation tool (migration validation service,
# Preview, 2026-11-19) compares a store POS shelf-price table in DuckDB (the "source", built on the runner) with its
# migrated copy in BigQuery, which carries four planted defects. The validator client (gcloud alpha bq migration
# validation run, bqms component, Java 11+) stages the source rows and aggregates in a short-lived bucket and starts a
# migration workflow; the backend compares in BigQuery and writes results.json. The run passes only if the validator
# finds exactly the defects the local reference finds. The bucket, both datasets and the workflow are deleted on exit.
# Errors are annotations with the project ID, bucket and long numbers redacted (logs are public).
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
DIR=$(mktemp -d)
TS=$(date +%s)
DS="mf_day61_${TS}"
RES_DS="mf_day61_results_${TS}"
BUCKET="mf-day61-${TS}-$(printf '%s' "$GCP_PROJECT_ID" | md5sum | cut -c1-8)"
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e "s/${BUCKET}/<bucket>/g" \
  -e 's/[0-9]{6,}/<number>/g' -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+/<email>/g' | tail -c 900; }
redact_long() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e "s/${BUCKET}/<bucket>/g" \
  -e 's/[0-9]{6,}/<number>/g' -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+/<email>/g' | head -c 3000; }
WORKFLOWS=""
cleanup() {
  for wf in $WORKFLOWS; do
    curl -s -o /dev/null -X DELETE -H "Authorization: Bearer $(gcloud auth print-access-token 2>/dev/null)" \
      "https://bigquerymigration.googleapis.com/v2/${wf}" || true
  done
  gcloud storage rm -r "gs://${BUCKET}" --quiet >/dev/null 2>&1 || true
  bq --quiet rm -r -f -d "${GCP_PROJECT_ID}:${DS}" >/dev/null 2>&1 || true
  bq --quiet rm -r -f -d "${GCP_PROJECT_ID}:${RES_DS}" >/dev/null 2>&1 || true
  rm -rf "$DIR"
}
trap cleanup EXIT
err() { echo "::error title=$1::$(redact < "$2")"; exit 1; }

# 1. The validator client: gcloud alpha + bqms components, Java 11+, the DuckDB JDBC driver (never auto-downloaded).
java -version > "$DIR/java" 2>&1 || err "Java 11+ is needed by the validation client" "$DIR/java"
GCLOUD=gcloud
if ! gcloud alpha bq migration validation run --help >/dev/null 2>&1; then
  gcloud components install alpha bqms --quiet > "$DIR/comp" 2>&1
fi
if ! gcloud alpha bq migration validation run --help >/dev/null 2>&1; then
  # The runner's gcloud has the component manager disabled: use a private SDK from the official tarball.
  curl -sSfL https://dl.google.com/dl/cloudsdk/channels/rapid/google-cloud-sdk.tar.gz | tar -xz -C "$DIR" \
    && "$DIR/google-cloud-sdk/bin/gcloud" components install alpha bqms --quiet > "$DIR/comp" 2>&1
  GCLOUD="$DIR/google-cloud-sdk/bin/gcloud"
  "$GCLOUD" config set project "$GCP_PROJECT_ID" --quiet >/dev/null 2>&1
  "$GCLOUD" alpha bq migration validation run --help >/dev/null 2>&1 \
    || err "gcloud alpha bq migration validation is not available" "$DIR/comp"
fi
mkdir -p "$DIR/drivers"
JDBC=""
for v in 1.4.1 1.4.0 1.3.2; do  # the Python duckdb that writes the file must match the JDBC driver's storage version
  if curl -sSfL -o "$DIR/drivers/duckdb_jdbc-${v}.0.jar" \
       "https://repo1.maven.org/maven2/org/duckdb/duckdb_jdbc/${v}.0/duckdb_jdbc-${v}.0.jar" 2>/dev/null; then
    JDBC=$v; break
  fi
  rm -f "$DIR/drivers/duckdb_jdbc-${v}.0.jar"
done
[ -n "$JDBC" ] || { echo "::error title=DuckDB JDBC driver download failed::Maven Central"; exit 1; }
pip install -q "duckdb==${JDBC}" > "$DIR/pip" 2>&1 || err "pip install duckdb failed" "$DIR/pip"
export BQMS_DRIVER_DIR="$DIR/drivers"

# 2. The source (DuckDB on the runner) and the migrated target (BigQuery, with the planted defects).
python validate_check.py --build-duckdb "$DIR/pos.duckdb" > "$DIR/err" 2>&1 || err "Building the DuckDB source failed" "$DIR/err"
bq --quiet --location=US mk -d --default_table_expiration 3600 "${GCP_PROJECT_ID}:${DS}" > "$DIR/err" 2>&1 \
  || err "Create dataset failed" "$DIR/err"
bq --quiet --location=US mk -d --default_table_expiration 86400 "${GCP_PROJECT_ID}:${RES_DS}" > "$DIR/err" 2>&1 \
  || err "Create results dataset failed" "$DIR/err"
python validate_check.py --target-sql "${GCP_PROJECT_ID}.${DS}" > "$DIR/target.sql"
bq --quiet --location=US query --nouse_legacy_sql --maximum_bytes_billed=20971520 < "$DIR/target.sql" \
  > "$DIR/err" 2>&1 || err "Loading the migrated table failed" "$DIR/err"
gcloud storage buckets create "gs://${BUCKET}" --location=US --uniform-bucket-level-access \
  --public-access-prevention --soft-delete-duration=0 > "$DIR/err" 2>&1 || err "Create bucket failed" "$DIR/err"

# 3. Run the validator (all three pillars: schema, aggregate, data). Exit 0 only means the samples were staged.
# The source table name is tried as schema.table, then bare, then catalog.schema.table (the DuckDB catalog is the
# file name); the first that samples wins. The root-cause lines of each failure are printed (logs are public).
OK=""
for NAME in main.shelf_prices shelf_prices pos.main.shelf_prices; do
  rm -rf "$DIR/cfg" "$DIR/out"
  python validate_check.py --config "$DIR/cfg" "$BUCKET" "$GCP_PROJECT_ID" "$DS" "$RES_DS" "$DIR/pos.duckdb" "$NAME"
  if "$GCLOUD" alpha bq migration validation run "$DIR/cfg/validation-config.yaml" --location=us \
       --labels=feature=day61 --quiet -- --output-dir="$DIR/out" > "$DIR/run.log" 2>&1; then
    OK=$NAME; break
  fi
  python validate_check.py --why "$DIR/run.log" > "$DIR/why"
  for f in $(find "$DIR/out" /tmp/validation_outputs -name run.log 2>/dev/null | head -2); do
    python validate_check.py --why "$f" >> "$DIR/why"
  done
  echo "::warning title=validation run failed for source name ${NAME}::$(redact_long < "$DIR/why")"
done
[ -n "$OK" ] || { echo "::error title=validation run failed (config or source side)::every source name failed; see the warnings"; exit 1; }
echo "::notice title=Google Cloud day 61 source::the DuckDB source table was sampled as ${OK}"
STATE="$DIR/out/run_state.json"
[ -f "$STATE" ] || STATE=$(find "$DIR/out" /tmp/validation_outputs -name run_state.json 2>/dev/null | head -1)
[ -n "$STATE" ] && [ -f "$STATE" ] || err "validation run started no workflow (no run_state.json)" "$DIR/run.log"
WORKFLOWS=$(python -c "import json,sys;s=json.load(open(sys.argv[1]));print(' '.join(s.get('workflow_names') or [s.get('workflow_name','')]))" "$STATE")
RUN_DIR=$(python -c "import json,sys;s=json.load(open(sys.argv[1]));print((s.get('gcs_paths') or [s.get('gcs_path','')])[0].rstrip('/'))" "$STATE")
grep -q "Could not initiate" "$DIR/run.log" && err "the validation workflow could not be started" "$DIR/run.log"

# 4. Wait for the backend: results.json appears in the run directory when the comparison has finished.
for i in $(seq 1 60); do
  if gcloud storage cat "${RUN_DIR}/results.json" > "$DIR/results.json" 2>/dev/null && [ -s "$DIR/results.json" ]; then
    echo "::notice title=Google Cloud day 61 timing::validation backend finished after about $((i * 15)) s (DuckDB JDBC ${JDBC})"
    break
  fi
  rm -f "$DIR/results.json"; sleep 15
done
if [ ! -s "$DIR/results.json" ]; then
  echo "SELECT status, error_message FROM \`${GCP_PROJECT_ID}.${RES_DS}.run_history\` ORDER BY started_at DESC LIMIT 1" \
    | bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 > "$DIR/hist" 2>&1
  err "no results.json after 15 min; latest run_history" "$DIR/hist"
fi
python validate_check.py --compare "$DIR/results.json"
