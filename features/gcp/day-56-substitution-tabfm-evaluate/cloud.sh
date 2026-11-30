#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): one AI.EVALUATE query scores TabFM (zero-shot, default model = TabFM v1.1 since
# the 2026-11-23 release) on 40 held-out grocery substitutions, with 160 past ones as context. Data is inlined, so no
# dataset or model is created and nothing needs cleaning up. A second, warning-only query pins model => 'TabFM 1.0'
# for comparison. A few KB scanned, capped at 20 MiB billed. Errors are redacted (project ID, long numbers).
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
DIR=$(mktemp -d); SQL="$DIR/q.sql"; OUT="$DIR/out.json"; OUT10="$DIR/out10.json"; ERR="$DIR/err.txt"
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' | tail -c "${1:-900}"; }
trap 'rm -rf "$DIR"' EXIT

# run_query OUTFILE [MODEL]: SQL goes in on stdin (a leading "--" comment would be read as a flag); retry transient errors
run_query() {
  python subs.py --sql ${2:+"$2"} > "$SQL"
  for wait in 15 45 0; do
    if bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 \
         --max_rows=100 < "$SQL" >"$1" 2>"$ERR"; then
      return 0
    fi
    if [ "$wait" = 0 ] || ! grep -qiE "internal error|transient|backendError|resource exhausted|429" "$1" "$ERR"; then break; fi
    echo "::warning title=BigQuery transient error::retrying in ${wait}s"; sleep "$wait"
  done
  return 1
}

if ! run_query "$OUT"; then
  echo "::error title=AI.EVALUATE (TabFM) query failed::$( (tail -c 600 "$ERR"; tail -c 600 "$OUT") | redact)"
  exit 1
fi
if ! run_query "$OUT10" "TabFM 1.0"; then
  echo "::warning title=model => 'TabFM 1.0' refused::$( (tail -c 400 "$ERR"; tail -c 400 "$OUT10") | redact 600)"
  : > "$OUT10"
fi
python subs.py --compare "$OUT" "$OUT10"
