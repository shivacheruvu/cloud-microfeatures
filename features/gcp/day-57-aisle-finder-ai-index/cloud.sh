#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): in a short-lived US dataset, create a plain 11-product table (no embedding
# column), then CREATE AI INDEX on its description (Preview, release note 2026-11-19) and:
#   1. poll INFORMATION_SCHEMA.AI_INDEXES until coverage is 100% (BigQuery embeds the rows inside the index);
#   2. insert a late product (oat milk) and poll again until the index covers all 12 rows, with nothing done by hand,
#      then poll the search itself until the oat milk is returned (AI_INDEXES coverage can say 100% before search sees
#      a new row: first run, 2026-11-30);
#   3. AI.SEARCH(TABLE products, 'shopper words', top_k => 3) for 9 queries (no column, no model named) and check them
#      against the answer key in ai_index.py; then the same with mode => 'HYBRID' as a warning-only comparison.
# If CREATE AI INDEX on a named column is refused, the AUTO COLUMNS form is tried. The dataset (and the index, which
# bills storage while it exists) is deleted on exit; tables also expire after an hour. Errors are annotations with
# the project ID redacted (logs are public). Billing: on-demand queries on 12 rows (10 MiB minimum each, capped) plus
# the index's embedding work and a few MB of index storage for a few minutes.
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
STAMP=$(date +%s)
DS="mf_day57_${STAMP}"
DIR=$(mktemp -d); SQL="$DIR/q.sql"; ERR="$DIR/err.txt"
CAP=20971520
MAX_CAP=1073741824
POLL=20; WAIT_MAX=900   # seconds per build
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' | tail -c 900; }
cleanup() { bq --quiet rm -r -f -d "${GCP_PROJECT_ID}:${DS}" >/dev/null 2>&1 || true; rm -rf "$DIR"; }
trap cleanup EXIT

if ! bq --quiet --location=US mk -d --default_table_expiration 3600 --label project:ai-frontier \
     "${GCP_PROJECT_ID}:${DS}" > "$ERR" 2>&1; then
  echo "::error title=Create dataset failed::$(redact < "$ERR")"; exit 1
fi

# run_query OUTFILE PART: SQL on stdin (a leading "--" comment would be read as a flag); retry transient errors
run_query() {
  local out="$1"
  python ai_index.py --sql "$2" "$DS" > "$SQL"
  for wait in 20 40 0; do
    if bq --quiet --project_id="$GCP_PROJECT_ID" --location=US --format=json \
         query --nouse_legacy_sql --nouse_cache --maximum_bytes_billed="$CAP" --max_rows=1000 < "$SQL" >"$out" 2>"$ERR"; then
      return 0
    fi
    local n; n=$(cat "$ERR" "$out" 2>/dev/null | grep -oE "[0-9]+ or higher required" | grep -oE "^[0-9]+" | head -1)
    if [ -n "$n" ] && [ "$n" -le "$MAX_CAP" ] && [ "$n" -gt "$CAP" ]; then
      echo "::notice title=Google Cloud day 57 billing::$2 needs maximum_bytes_billed of at least $((n / 1048576)) MiB; re-running with that cap"
      CAP=$n; continue
    fi
    if [ "$wait" = 0 ] || ! grep -qiE "internal error|transient|backendError|not ready|try again" "$out" "$ERR"; then break; fi
    echo "::warning title=BigQuery transient error::retrying in ${wait}s"; sleep "$wait"
  done
  return 1
}
fail() { echo "::error title=Day 57 $1 failed::$( (tail -c 600 "$ERR"; tail -c 600 "$2") | redact)"; exit 1; }

# wait_indexed ROWS LABEL: poll AI_INDEXES until the index covers ROWS rows; a timeout is a warning (search decides)
wait_indexed() {
  local start=$SECONDS rc msg
  while :; do
    if ! run_query "$DIR/status.json" status; then
      echo "::warning title=Day 57 $2::INFORMATION_SCHEMA.AI_INDEXES refused ($( (tail -c 300 "$ERR"; tail -c 300 "$DIR/status.json") | redact)); waiting 240s instead"
      sleep 240; return 0
    fi
    msg=$(python ai_index.py --status "$DIR/status.json" "$1"); rc=$?
    [ $rc = 0 ] && { echo "::notice title=Google Cloud day 57 $2::index built after $((SECONDS - start))s: $msg"; return 0; }
    [ $rc = 1 ] && { echo "$msg" | grep "::error"; exit 1; }
    if [ $((SECONDS - start)) -ge $WAIT_MAX ]; then
      echo "::warning title=Day 57 $2::index not at 100% after ${WAIT_MAX}s ($msg); searching anyway"
      return 0
    fi
    sleep $POLL
  done
}

run_query "$DIR/setup.json" setup || fail "CREATE TABLE" "$DIR/setup.json"
if ! run_query "$DIR/index.json" index; then
  first=$( (tail -c 300 "$ERR"; tail -c 300 "$DIR/index.json") | redact)
  run_query "$DIR/index.json" index_auto || fail "CREATE AI INDEX (description: $first; AUTO COLUMNS)" "$DIR/index.json"
  echo "::notice title=Google Cloud day 57 index form::CREATE AI INDEX on (description) was refused ($first); (AUTO COLUMNS) was accepted"
else
  echo "::notice title=Google Cloud day 57 index form::CREATE AI INDEX products_idx ON products(description) accepted"
fi
wait_indexed 11 "first build"
run_query "$DIR/fresh.json" fresh || fail "late INSERT" "$DIR/fresh.json"
wait_indexed 12 "late row"
# wait_searchable: poll AI.SEARCH for the late product's query until it comes back (a timeout is a warning)
start=$SECONDS
while :; do
  run_query "$DIR/probe.json" probe || fail "AI.SEARCH probe" "$DIR/probe.json"
  msg=$(python ai_index.py --probe "$DIR/probe.json"); rc=$?
  if [ $rc = 0 ]; then echo "::notice title=Google Cloud day 57 late row searchable::the oat milk inserted after the build was returned by AI.SEARCH $((SECONDS - start))s after the coverage view reached 100% ($msg)"; break; fi
  if [ $((SECONDS - start)) -ge $WAIT_MAX ]; then echo "::warning title=Day 57 late row::not returned by AI.SEARCH after ${WAIT_MAX}s ($msg)"; break; fi
  sleep $POLL
done

run_query "$DIR/search.json" search || fail "AI.SEARCH through the AI index" "$DIR/search.json"
if ! run_query "$DIR/hybrid.json" search_hybrid; then
  echo "::warning title=Day 57 mode => 'HYBRID' refused::$( (tail -c 300 "$ERR"; tail -c 300 "$DIR/hybrid.json") | redact)"
  : > "$DIR/hybrid.json"
fi
python ai_index.py --compare "$DIR/search.json" "$DIR/hybrid.json"
