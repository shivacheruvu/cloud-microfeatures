#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): in a short-lived US dataset,
#   1. CREATE TABLE products: 16 grocery products (4 store brands x 4 aisles) with an AI.EMBED embedding of name +
#      description (built-in embeddinggemma-300m); the brand is a separate column the embedding never sees;
#   2. embed the 8 shopper phrases (without the brand) with the same model;
#   3. run VECTOR_SEARCH twice per query, top_k 2: semantic only, then hybrid with lexical_search_columns =>
#      ['brand'] and lexical_search_query_value => the brand (Preview, BigQuery release notes 2026-06-25);
#   4. check against the answer key in brand_search.py.
# The dataset is deleted on exit (tables also expire after an hour). Errors are annotations with the project ID and
# long numbers redacted (logs are public). Billing: on-demand queries on 16 rows (10 MiB minimum each, capped at
# 20 MiB) plus 24 short embeddings: a fraction of a cent.
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
DS="mf_day64_$(date +%s)"
DIR=$(mktemp -d); ERR="$DIR/err.txt"
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' | tail -c 900; }
cleanup() { bq --quiet rm -r -f -d "${GCP_PROJECT_ID}:${DS}" >/dev/null 2>&1 || echo "::warning title=Day 64 cleanup::dataset delete failed; it expires in an hour"; rm -rf "$DIR"; }
trap cleanup EXIT

if ! bq --quiet --location=US mk -d --default_table_expiration 3600 "${GCP_PROJECT_ID}:${DS}" > "$ERR" 2>&1; then
  echo "::error title=Day 64 create dataset failed::$(redact < "$ERR")"; exit 1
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
fail() { echo "::error title=Day 64 $1 failed::$( (tail -c 600 "$ERR"; tail -c 600 "$2") | redact)"; exit 1; }

python brand_search.py --sql setup "$DS" > "$DIR/setup.sql"
run_sql "$DIR/setup.sql" "$DIR/setup.json" || fail "CREATE TABLE with AI.EMBED" "$DIR/setup.json"
python brand_search.py --sql qemb "$DS" > "$DIR/qemb.sql"
run_sql "$DIR/qemb.sql" "$DIR/qemb.json" || fail "shopper phrase embeddings" "$DIR/qemb.json"
python brand_search.py --search "$DS" "$DIR/qemb.json" > "$DIR/search.sql" || exit 1
START=$SECONDS
run_sql "$DIR/search.sql" "$DIR/search.json" || fail "VECTOR_SEARCH (semantic + hybrid)" "$DIR/search.json"
echo "::notice title=Google Cloud day 64 timing::16 VECTOR_SEARCH calls (8 semantic, 8 hybrid) in one query, $((SECONDS - START))s"
python brand_search.py --check "$DIR/search.json"
