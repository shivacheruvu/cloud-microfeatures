#!/usr/bin/env bash
# Cloud run (GitHub Actions): on Databricks Free Edition, seed a scratch schema with 24 order messages, create a
# one-task Lakeflow job whose task is a native AI Function task (ai_function_task with ai_classify 2.1 and 7 inline
# labels, Beta 2026-11-13; no compute settings), run it, and check every message gets a label with no errors and the
# labels agree with the answer key. An inactive workspace or a missing task type is a warning. Job and schema are
# deleted on exit. Hostname, user name and IDs are never printed.
set -euo pipefail
python triage.py --databricks
