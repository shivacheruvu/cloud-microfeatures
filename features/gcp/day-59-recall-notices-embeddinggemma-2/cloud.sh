#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): two BigQuery queries embed six long recall bulletins (~4,000 tokens each, the
# recalled product named only past token 2,048) and six catalog products with AI.EMBED, then score all 36 pairs with
# COSINE_DISTANCE. Query 1 uses embeddinggemma-2 (Preview, 8,192-token context, 2026-11-23) and must pass the checks in
# recall_match.py; query 2 uses embeddinggemma-300m (2,048 tokens) for comparison and is warning-only. Everything is
# inlined in the SQL: nothing is created, nothing to clean up. Both models are built in (BigQuery slots, no Vertex AI
# endpoint). Errors are annotations with the project ID and long numbers redacted.
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
DIR=$(mktemp -d); trap 'rm -rf "$DIR"' EXIT
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' | tail -c 900; }
LAST_ERR=""

run_query() {  # $1 = model, $2 = output file; retries only BigQuery's transient errors
  local sql="$DIR/q$RANDOM.sql" err="$DIR/err$RANDOM.txt"
  python recall_match.py --sql "$1" > "$sql"
  for wait in 20 60 0; do
    # SQL goes in on stdin: as an argument, its leading "--" comment would be read as a flag.
    if bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 \
         --max_rows=1000 < "$sql" >"$2" 2>"$err"; then return 0; fi
    if [ "$wait" = 0 ] || ! grep -qiE "internal error|transient|backendError|429" "$2" "$err"; then break; fi
    echo "::warning title=BigQuery transient error::retrying in ${wait}s"; sleep "$wait"
  done
  LAST_ERR=$( (tail -c 600 "$err"; tail -c 600 "$2") | redact)
  return 1
}

if ! run_query embeddinggemma-2 "$DIR/g2.json"; then
  echo "::error title=AI.EMBED (embeddinggemma-2) query failed::${LAST_ERR}"
  exit 1
fi
python recall_match.py --check embeddinggemma-2 "$DIR/g2.json"; rc=$?

if run_query embeddinggemma-300m "$DIR/g300.json"; then
  python recall_match.py --check embeddinggemma-300m "$DIR/g300.json"
else
  echo "::warning title=AI.EMBED (embeddinggemma-300m) on long bulletins failed::${LAST_ERR}"
fi
exit $rc
