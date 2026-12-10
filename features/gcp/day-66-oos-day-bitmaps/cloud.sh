#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): one BigQuery query rolls up 35 inlined out-of-stock day bitmaps (4 stores x 8
# products, 4 BYTES = 28 days, plus 3 resent ones) with BIT_OR / BIT_AND per product and BIT_XOR per resent product
# (BYTES in bitwise aggregates, GA, Google Cloud release notes 2026-12-09). Every hex result must equal the local
# DuckDB + plain Python answer. A second query checks that a 3-byte bitmap next to a 4-byte one is refused
# (informational). Bitmaps are inlined in the SQL: nothing is created, nothing needs cleaning up. Errors are printed
# with the project ID redacted (logs are public).
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
SQL=$(mktemp); OUT=$(mktemp); ERR=$(mktemp)
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' | tail -c 700; }
trap 'rm -f "$SQL" "$OUT" "$ERR"' EXIT
bqq() {  # SQL goes in on stdin: as an argument, a leading "--" comment would be read as a flag.
  bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 --max_rows=100 \
    < "$SQL" >"$OUT" 2>"$ERR"
}

# 1. guard (informational): unequal BYTES lengths must fail.
python oos_bitmaps.py --guard-sql > "$SQL"
if bqq; then
  echo "::warning title=Day 66 length guard::BIT_OR accepted a 3-byte and a 4-byte bitmap ($(tr -d '\n ' < "$OUT" | tail -c 120))"
else
  echo "::notice title=Day 66 length guard::BIT_OR refused BYTES of different lengths: $( (tail -c 300 "$ERR"; tail -c 300 "$OUT") | grep -oiE '[^"]{0,60}length[^"]{0,100}' | head -1 | redact)"
fi

# 2. main query (required)
python oos_bitmaps.py --sql > "$SQL"
for wait in 10 30 0; do
  if bqq; then
    python oos_bitmaps.py --compare "$OUT"
    exit $?
  fi
  if [ "$wait" = 0 ] || ! grep -qiE "internal error|transient|backendError" "$OUT" "$ERR"; then break; fi
  echo "::warning title=BigQuery transient error::retrying in ${wait}s"; sleep "$wait"
done
echo "::error title=Day 66 BIT_OR/BIT_AND/BIT_XOR on BYTES query failed::$( (tail -c 600 "$ERR"; tail -c 600 "$OUT") | redact)"
exit 1
