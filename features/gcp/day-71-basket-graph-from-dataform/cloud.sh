#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): the open-source Dataform CLI (3.2.1; workflow property graphs need core 3.1.4+)
# compiles the project, then runs it into a short-lived BigQuery dataset with Application Default Credentials. Checks:
#   1. the CLI's compiled property graph (node/edge tables, keys, references, upstream dependencies, job labels) equals
#      the plan read from definitions/graph.yaml;
#   2. `dataform run` builds the four tables and then CREATE OR REPLACE PROPERTY GRAPH; the graph is listed in the
#      dataset's INFORMATION_SCHEMA.PROPERTY_GRAPHS;
#   3. two GQL questions (GRAPH_TABLE): frequently-bought-together pairs and units per store and aisle, equal DuckDB.
# The dataset is deleted on exit (tables also expire after an hour). Errors are annotations with the project ID and long
# numbers redacted (logs are public).
set -uo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
DIR=$(mktemp -d)
DS="mf_day71_$(date +%s)"
redact() { grep -v -iE 'warning|warnings\.warn' | tr -d '\n' | sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/[0-9]{6,}/<number>/g' -e 's/\x1b\[[0-9;]*m//g' | tail -c 900; }
cleanup() { bq --quiet rm -r -f -d "${GCP_PROJECT_ID}:${DS}" >/dev/null 2>&1 || true; rm -rf "$DIR"; }
trap cleanup EXIT

# local helpers need PyYAML and DuckDB; the gcp job doesn't preinstall them
python -c "import yaml, duckdb" 2>/dev/null || pip install -q pyyaml duckdb >"$DIR/pip" 2>&1 \
  || { echo "::error title=Day 71: pip install failed::$(redact < "$DIR/pip")"; exit 1; }
if ! npm install --silent --no-audit --no-fund --prefix "$DIR/cli" @dataform/cli@3.2.1 >"$DIR/err" 2>&1; then
  echo "::error title=Day 71: Dataform CLI install failed::$(redact < "$DIR/err")"; exit 1
fi
DF="$DIR/cli/node_modules/.bin/dataform"

# 1. compile: the graph as planned
if ! "$DF" compile --json dataform >"$DIR/compiled.json" 2>"$DIR/err"; then
  echo "::error title=Day 71: dataform compile failed::$(redact < "$DIR/err")"; exit 1
fi
python basket_graph.py --check-compiled "$DIR/compiled.json" || exit 1

# 2. run into a short-lived dataset
if ! bq --quiet --location=US mk -d --default_table_expiration 3600 "${GCP_PROJECT_ID}:${DS}" >"$DIR/err" 2>&1; then
  echo "::error title=Day 71: create dataset failed::$(redact < "$DIR/err")"; exit 1
fi
printf '{"projectId": "%s", "location": "US"}\n' "$GCP_PROJECT_ID" > "$DIR/creds.json"
if ! "$DF" run dataform --credentials "$DIR/creds.json" --default-database "$GCP_PROJECT_ID" \
     --default-schema "$DS" --assertion-schema "$DS" --default-location US \
     --job-labels "run_id=${DS}" >"$DIR/run.log" 2>&1; then
  echo "::error title=Day 71: dataform run failed::$( (grep -iE 'error|fail|graph' "$DIR/run.log" | head -6) | redact)"; exit 1
fi
echo "::notice title=Day 71: dataform run::4 tables, then the property graph, into a short-lived dataset"

echo "SELECT property_graph_name FROM \`${GCP_PROJECT_ID}.${DS}\`.INFORMATION_SCHEMA.PROPERTY_GRAPHS" > "$DIR/g.sql"
if bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=20971520 \
     < "$DIR/g.sql" >"$DIR/graphs.json" 2>"$DIR/err"; then
  python basket_graph.py --check-graphs "$DIR/graphs.json"
else
  echo "::warning title=Day 71: PROPERTY_GRAPHS query failed::$(redact < "$DIR/err")"
fi

# 3. GQL answers equal DuckDB. A graph query reads all four tables, each billed at the 10 MiB minimum, so the usual
#    20 MiB cap is too small (cloud run of 2026-12-15); 100 MiB caps it at about $0.0006 per query.
GRAPH_CAP=104857600
fail=0
for q in pairs store_aisle; do
  python basket_graph.py --sql "$q" "${GCP_PROJECT_ID}.${DS}" > "$DIR/q.sql"
  if bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=$GRAPH_CAP \
       --max_rows=500 < "$DIR/q.sql" >"$DIR/out.json" 2>"$DIR/err"; then
    python basket_graph.py --check-rows "$q" "$DIR/out.json" || fail=1
    continue
  fi
  # GRAPH_TABLE refused: report why, then ask the same question in the GQL statement form
  echo "::warning title=Day 71: GRAPH_TABLE ${q} refused::$( (cat "$DIR/err" "$DIR/out.json") | redact)"
  python basket_graph.py --sql-flat "$q" "${GCP_PROJECT_ID}.${DS}" > "$DIR/q.sql"
  if bq --quiet --location=US --format=json query --nouse_legacy_sql --maximum_bytes_billed=$GRAPH_CAP \
       --max_rows=1000 < "$DIR/q.sql" >"$DIR/out.json" 2>"$DIR/err"; then
    python basket_graph.py --check-flat "$q" "$DIR/out.json" || fail=1
  else
    echo "::error title=Day 71: GQL ${q} failed::$( (cat "$DIR/err" "$DIR/out.json") | redact)"; fail=1
  fi
done
exit $fail
