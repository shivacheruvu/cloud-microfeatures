#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): in a short-lived US dataset,
#   1. CREATE TABLE shelf (16 products) and wanted (4 out-of-stock items), each with a 5-number shelf-profile
#      embedding (ARRAY<FLOAT64>, hand-made, no model);
#   2. VECTOR_SEARCH single query syntax (GA, BigQuery release notes 2026-12-16): one search per out-of-stock item,
#      query_value => [...], top_k 3, COSINE, four searches in one query;
#   3. the same searches in the batch form (TABLE wanted as the query table);
#   4. both must equal the local answer key in substitutes.py (same SKUs and order, distances within 1e-9).
# The dataset is deleted on exit (tables also expire after an hour). Errors are annotations with the project ID and
# long numbers redacted (logs are public). Billing: three tiny on-demand queries (10 MiB minimum each, capped at
# 20 MiB billed): a fraction of a cent.
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
DS="mf_day75_$(date +%s)"
DIR=$(mktemp -d); ERR="$DIR/err.txt"
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' | tail -c 900; }
cleanup() { bq --quiet rm -r -f -d "${GCP_PROJECT_ID}:${DS}" >/dev/null 2>&1 || echo "::warning title=Day 75 cleanup::dataset delete failed; it expires in an hour"; rm -rf "$DIR"; }
trap cleanup EXIT

if ! bq --quiet --location=US mk -d --default_table_expiration 3600 "${GCP_PROJECT_ID}:${DS}" > "$ERR" 2>&1; then
  echo "::error title=Day 75 create dataset failed::$(redact < "$ERR")"; exit 1
fi

# run_sql SQLFILE OUTFILE: SQL on stdin (a leading "--" comment would be read as a flag); retries transient errors
run_sql() {
  for wait in 20 40 0; do
    if bq --quiet --project_id="$GCP_PROJECT_ID" --location=US --format=json query --nouse_legacy_sql \
         --nouse_cache --maximum_bytes_billed=20971520 --max_rows=1000 < "$1" > "$2" 2> "$ERR"; then
      return 0
    fi
    if [ "$wait" = 0 ] || ! grep -qiE "internal error|transient|backendError|try again" "$2" "$ERR"; then break; fi
    echo "::warning title=BigQuery transient error::retrying in ${wait}s"; sleep "$wait"
  done
  return 1
}
fail() { echo "::error title=Day 75 $1 failed::$( (tail -c 600 "$ERR"; tail -c 600 "$2") | redact)"; exit 1; }

python substitutes.py --sql setup "$DS" > "$DIR/setup.sql"
run_sql "$DIR/setup.sql" "$DIR/setup.json" || fail "CREATE TABLE shelf / wanted" "$DIR/setup.json"
python substitutes.py --sql single "$DS" > "$DIR/single.sql"
START=$SECONDS
run_sql "$DIR/single.sql" "$DIR/single.json" || fail "VECTOR_SEARCH single query syntax" "$DIR/single.json"
T1=$((SECONDS - START))
python substitutes.py --sql batch "$DS" > "$DIR/batch.sql"
START=$SECONDS
run_sql "$DIR/batch.sql" "$DIR/batch.json" || fail "VECTOR_SEARCH batch form" "$DIR/batch.json"
T2=$((SECONDS - START))
echo "::notice title=Google Cloud day 75 timing::4 single-form searches in one query ${T1}s; 1 batch-form search over 4 query rows ${T2}s (wall clock incl. bq start-up)"
python substitutes.py --check "$DIR/single.json" "$DIR/batch.json"
