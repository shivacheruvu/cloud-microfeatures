#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): tokenize 221 inlined loyalty-card rows with FPE_ENCRYPT (FF1, GA, BigQuery release
# notes 2026-12-09), do the cross-channel join on tokens only, decrypt back with FPE_DECRYPT, and require every number
# to equal the local DuckDB answer on the real card numbers. The keyset is a fresh raw test keyset (KEYS.NEW_KEYSET)
# inside the script: nothing is created or stored, nothing needs cleaning up. Errors are printed with the project ID
# redacted (logs are public).
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
SQL=$(mktemp); OUT=$(mktemp); ERR=$(mktemp)
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' | tail -c "${1:-700}"; }
trap 'rm -f "$SQL" "$OUT" "$ERR"' EXIT
bqq() {  # SQL goes in on stdin: as an argument, a leading "--" comment would be read as a flag.
  bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 --max_rows=100 \
    < "$SQL" >"$OUT" 2>"$ERR"
}
msg() {  # the BigQuery error text without the "Error processing job '<id>':" prefix, first 340 characters
  (cat "$ERR"; cat "$OUT") | grep -viE 'warn' | tr -d '\n' | sed -E -e "s/.*Error processing job '[^']*': *//" -e 's/^[^A-Za-z]*//' \
    | redact 100000 | head -c 340
}

# 1. find the keyset form BigQuery accepts (one-row FPE_ENCRYPT probe per candidate)
n=$(python loyalty_fpe.py --keysets | wc -l); pick=""; tried=""
for i in $(seq 0 $((n - 1))); do
  python loyalty_fpe.py --probe-sql "$i" > "$SQL"
  if bqq; then pick=$i; break; fi
  tried="$tried [#$i] $(msg)"
done
if [ -z "$pick" ]; then
  echo "::error title=Day 67 no FPE keyset form accepted::$(echo "$tried" | head -c 1800)"
  exit 1
fi
form=$(python loyalty_fpe.py --keysets | sed -n "$((pick + 1))p")

# 2. guard (informational): a keyset for 5 digits breaks the POW(radix, length) >= 1,000,000 rule
python loyalty_fpe.py --guard-sql "$pick" > "$SQL"
if bqq; then
  guard="a 5-digit FPE was accepted (unexpected)"
else
  guard="5-digit FPE refused: $(msg)"
fi

# 3. main script (required)
python loyalty_fpe.py --sql "$pick" > "$SQL"
for wait in 10 30 0; do
  if bqq; then
    echo "::notice title=Day 67 keyset form::accepted: ${form//\'/}; earlier forms refused:$(echo "${tried:- none}" | head -c 900). Guard: $(echo "$guard" | tail -c 300)"
    python loyalty_fpe.py --compare "$OUT" && exit 0
    echo "::error title=Day 67 compare step failed::the BigQuery script ran; the local comparison did not pass (see above)"
    exit 1
  fi
  if [ "$wait" = 0 ] || ! grep -qiE "internal error|transient|backendError" "$OUT" "$ERR"; then break; fi
  echo "::warning title=BigQuery transient error::retrying in ${wait}s"; sleep "$wait"
done
echo "::error title=Day 67 FPE query failed (keyset form ${pick})::$( (tail -c 600 "$ERR"; tail -c 600 "$OUT") | redact)"
exit 1
