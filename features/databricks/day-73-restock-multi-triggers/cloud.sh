#!/usr/bin/env bash
# Cloud run (GitHub Actions): no SQL warehouse or cluster needed, nothing ever runs. Creates a scratch schema and volume,
# one Lakeflow job with three triggers in the `triggers` array (file arrival on the volume, a 05:30 America/Chicago
# schedule, every 4 hours), all PAUSED, each overriding the `source` job parameter. Reads it back, replaces the array
# with two triggers, sends three invalid specs that must be refused (6 triggers, triggers + legacy schedule, continuous
# + periodic), then deletes the job, the volume, the schema and the workspace folder. Every outcome must equal the
# local model. The workspace hostname and IDs are never printed.
set -euo pipefail
cd "$(dirname "$0")"
python restock_triggers.py --databricks
