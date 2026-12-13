#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): the open-source Dataform CLI (3.2.1, core 3.1.3+ = custom BigQuery job labels)
# compiles the project, then runs it into a short-lived BigQuery dataset with Application Default Credentials. Checks:
#   1. the CLI's compiled job labels equal the local plan, and a reserved label prefix (goog-) is refused at compile;
#   2. every top-level job of the run, read back from region-us.INFORMATION_SCHEMA.JOBS_BY_USER by its per-run
#      run_id label (passed with --job-labels), carries the planned labels: 4 distinct sets, cost_center on every job;
#   3. the four models' rows in BigQuery equal the local DuckDB rows.
# The dataset is deleted on exit (tables also expire after an hour). Errors are annotations with the project ID and long
# numbers redacted (logs are public).
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
DIR=$(mktemp -d)
DS="mf_day69_$(date +%s)"
redact() { tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' -e 's/\x1b\[[0-9;]*m//g' | tail -c 900; }
cleanup() { bq --quiet rm -r -f -d "${GCP_PROJECT_ID}:${DS}" >/dev/null 2>&1 || true; rm -rf "$DIR"; }
trap cleanup EXIT

if ! npm install --silent --no-audit --no-fund --prefix "$DIR/cli" @dataform/cli@3.2.1 >"$DIR/err" 2>&1; then
  echo "::error title=Day 69: Dataform CLI install failed::$(redact < "$DIR/err")"; exit 1
fi
DF="$DIR/cli/node_modules/.bin/dataform"

# 1. compile: labels as planned, reserved prefix refused
if ! "$DF" compile --json dataform >"$DIR/compiled.json" 2>"$DIR/err"; then
  echo "::error title=Day 69: dataform compile failed::$(redact < "$DIR/err")"; exit 1
fi
python chargeback_labels.py --check-compiled "$DIR/compiled.json" || exit 1
cp -r dataform "$DIR/bad"
printf '  goog-team: store-ops\n' >> "$DIR/bad/workflow_settings.yaml"
if "$DF" compile --json "$DIR/bad" >/dev/null 2>"$DIR/err"; then
  echo "::warning title=Day 69: reserved label prefix accepted::a goog- job label key compiled"
else
  echo "::notice title=Day 69: reserved prefix refused::$(grep -o 'Invalid job label key[^.]*' "$DIR/err" | head -1 | redact)"
fi

# 2. run into a short-lived dataset; per-run label to find this run's jobs
if ! bq --quiet --location=US mk -d --default_table_expiration 3600 "${GCP_PROJECT_ID}:${DS}" >"$DIR/err" 2>&1; then
  echo "::error title=Day 69: create dataset failed::$(redact < "$DIR/err")"; exit 1
fi
printf '{"projectId": "%s", "location": "US"}\n' "$GCP_PROJECT_ID" > "$DIR/creds.json"
if ! "$DF" run dataform --credentials "$DIR/creds.json" --default-database "$GCP_PROJECT_ID" \
     --default-schema "$DS" --assertion-schema "$DS" --default-location US \
     --job-labels "run_id=${DS}" >"$DIR/run.log" 2>&1; then
  echo "::error title=Day 69: dataform run failed::$( (grep -iE 'error|fail' "$DIR/run.log" | head -5) | redact)"; exit 1
fi
echo "::notice title=Day 69: dataform run::finished into a short-lived dataset (6 actions planned)"

cat > "$DIR/jobs.sql" <<'SQL'
SELECT statement_type, total_bytes_billed,
  ARRAY(SELECT AS STRUCT key, value FROM UNNEST(labels) ORDER BY key) AS labels
FROM `region-us`.INFORMATION_SCHEMA.JOBS_BY_USER
WHERE creation_time > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 2 HOUR)
  AND parent_job_id IS NULL
  AND EXISTS (SELECT 1 FROM UNNEST(labels) WHERE key = 'run_id' AND value = @run)
SQL
ok=1
for attempt in 1 2 3 4 5 6; do
  if bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 \
       --parameter="run::${DS}" --max_rows=500 < "$DIR/jobs.sql" >"$DIR/jobs.json" 2>"$DIR/err"; then
    final=""; [ "$attempt" = 6 ] && final=final
    python chargeback_labels.py --check-jobs "$DIR/jobs.json" $final; rc=$?
    if [ "$rc" = 0 ]; then ok=0; break; fi
    if [ "$rc" = 1 ]; then break; fi
  else
    echo "::warning title=Day 69: JOBS_BY_USER query failed::$(redact < "$DIR/err")"
  fi
  sleep 20
done
[ "$ok" = 0 ] || exit 1

# 3. model rows equal local (DuckDB is the local engine; the gcp job doesn't preinstall it)
python -c "import duckdb" 2>/dev/null || pip install -q duckdb >"$DIR/pip" 2>&1 \
  || { echo "::error title=Day 69: pip install duckdb failed::$(redact < "$DIR/pip")"; exit 1; }
fail=0
for t in basket_lines store_daily_sales aisle_mix store_leaderboard; do
  echo "SELECT * FROM \`${GCP_PROJECT_ID}.${DS}.${t}\` ORDER BY $(python chargeback_labels.py --order "$t")" > "$DIR/q.sql"
  if bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 \
       --max_rows=500 < "$DIR/q.sql" >"$DIR/out.json" 2>"$DIR/err"; then
    python chargeback_labels.py --check-rows "$t" "$DIR/out.json" || fail=1
  else
    echo "::error title=Day 69: reading ${t} failed::$(redact < "$DIR/err")"; fail=1
  fi
done
exit $fail
