#!/usr/bin/env bash
# Cloud run (GitHub Actions): on the workspace's serverless SQL warehouse (Statement Execution API), ai_mask version
# 2.0 (Beta, Databricks platform release notes 2026-11-23) masks names, emails, phone numbers and street addresses in
# 12 synthetic grocery delivery notes. Each row must come back as a VARIANT response with metadata.version 2.0 and no
# error; leaks, the email/phone guard, lost grocery words and matches with the reference text are reported. Read-only:
# the notes are inlined, nothing is created. Hostname and user name are never printed. A refused workspace or a
# version 2.0 preview that is switched off is a warning.
set -euo pipefail
python mask_notes.py --databricks
