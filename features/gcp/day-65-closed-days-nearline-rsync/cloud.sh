#!/usr/bin/env bash
# Cloud run (GitHub Actions, keyless): archive closed POS store-days into Nearline with `gcloud storage rsync
# --storage-class` (Google Cloud CLI 595.0.0, 2026-12-08) on a short-lived Standard bucket (soft delete off): night 1
# syncs 12 closed files (and once more with plain rsync for comparison), night 2 syncs again after 2026-12-05 closes.
# Requires all 15 archive objects to be NEARLINE with the local MD5, the 12 night-1 objects untouched on night 2, and
# plain rsync to have landed 12 STANDARD objects. The bucket is deleted on exit (leftovers of an interrupted run first).
# Cost: 27 objects of ~300 bytes, ~40 operations.
# Fix-forward 2026-12-08: the runner's preinstalled gcloud (591.0.0 on the first run) predates the flag, so this run
# alone fetches CLI 595.0.0 into a temp folder (same sign-in: the auth action's credential file) and puts it first on
# PATH; other days keep the runner's gcloud. If the download fails the run warns and skips.
set -euo pipefail
: "${GCP_PROJECT_ID:?}"
cd "$(dirname "$0")"
redact() { sed -E -e "s/${GCP_PROJECT_ID}/<project>/g" -e 's/cmf-d65-[a-z0-9-]+/<bucket>/g' -e 's/[0-9]{6,}/<number>/g'; }
CLI_VERSION=595.0.0
SDK=$(mktemp -d); trap 'rm -rf "$SDK"' EXIT
if ! gcloud storage rsync --help 2>/dev/null | grep -q -- '--storage-class'; then
  url="https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/google-cloud-cli-${CLI_VERSION}-linux-x86_64.tar.gz"
  if curl -fsSL --retry 3 "$url" | tar -xz -C "$SDK" 2>/dev/null && [ -x "$SDK/google-cloud-sdk/bin/gcloud" ]; then
    export PATH="$SDK/google-cloud-sdk/bin:$PATH"
    export CLOUDSDK_CORE_DISABLE_PROMPTS=1 CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK=1
    gcloud config set project "$GCP_PROJECT_ID" --quiet >/dev/null 2>&1 || true
  else
    echo "::warning title=Google Cloud day 65 setup::could not download Google Cloud CLI ${CLI_VERSION}; the run will skip"
  fi
fi
python archive_sync.py --cloud 2>&1 | redact
