# Day 65 · Google Cloud · Closed POS days archived straight into Nearline with `rsync --storage-class`

**New platform feature:** the **`--storage-class` flag for `gcloud storage rsync`** (Google Cloud CLI **595.0.0,
2026-12-08**): "Added --storage-class flag to gcloud storage rsync to specify the storage class of destination
objects." From the [Google Cloud CLI release notes](https://docs.cloud.google.com/sdk/docs/release-notes) (also listed
under Cloud Storage on the [Google Cloud release notes](https://cloud.google.com/release-notes), 2026-12-08); docs:
[`gcloud storage rsync`](https://docs.cloud.google.com/sdk/gcloud/reference/storage/rsync) and
[Storage classes](https://docs.cloud.google.com/storage/docs/storage-classes). Runs on a free-tier-sized bucket.

## What it does
Once a store day is closed its POS file never changes and is only read for audits, so it belongs in Nearline. The
nightly job mirrors the local `pos-closed/` folder (`date=D/store=S.csv`) to the bucket with `rsync`.
[`archive_sync.py`](archive_sync.py) builds the files and the plan locally, and in the cloud run:

1. creates a short-lived bucket with default class **Standard** and soft delete off;
2. **night 1:** 4 closed days x 3 stores = 12 files: `gcloud storage rsync pos-closed gs://B/archive --recursive
   --storage-class=NEARLINE`, and for comparison the old way, plain `rsync` into `archive-old/`;
3. **night 2:** 2026-12-05 closes (3 more files) and the same `rsync --storage-class=NEARLINE` runs again;
4. requires `archive/` to hold exactly the 15 files, **all NEARLINE**, each with the local MD5 and size; the 12
   night-1 objects to keep their generation (rsync skipped them, nothing was rewritten); and `archive-old/` to hold
   12 **STANDARD** objects: the rewrites the flag saves;
5. deletes the bucket (and leftovers of an interrupted run first).

If the gcloud it finds is older than 595.0.0, `archive_sync.py` warns and skips without creating anything. **Fix-forward (2026-12-08):** the first cloud run found the runner's preinstalled CLI at 591.0.0 and skipped, so [`cloud.sh`](cloud.sh) now fetches CLI 595.0.0 into a temp folder for this day only (same keyless sign-in) and puts it first on `PATH`; the other days keep the runner's gcloud.

## Why it matters
Before 595.0.0, `rsync` wrote every object in the bucket's default class. Archiving into a colder class meant either
a second pass (`gcloud storage objects update --storage-class`, one rewrite per object, each a billed operation) or
changing the bucket default for everything, including hot data. Now one `rsync` both mirrors and tiers, and a re-run
only touches new files.

## How to run
```bash
python features/gcp/day-65-closed-days-nearline-rsync/archive_sync.py   # local plan, writes result.json
pytest -q tests/test_day65_gcp_rsync_storage_class.py                    # fake gcloud with rsync semantics
bash features/gcp/day-65-closed-days-nearline-rsync/cloud.sh             # GitHub Actions (keyless)
```

## Cost
27 objects of about 300 bytes (4.6 KB in Nearline) for a few seconds and about 40 Cloud Storage operations per run.
Nearline's 30-day minimum on 4.6 KB is a fraction of a millionth of a dollar: effectively $0.00.

## Result (local plan)
| | Files copied | Files skipped | Objects in Standard | Rewrites to reach Nearline |
|---|---|---|---|---|
| Plain `rsync` (old way), night 1 | 12 | 0 | 12 | 12 |
| `rsync --storage-class=NEARLINE`, night 1 | 12 | 0 | 0 | 0 |
| `rsync --storage-class=NEARLINE`, night 2 | 3 | 12 | 0 | 0 |

15 closed store-days, 90 POS summary rows, 4610 bytes; per-file MD5s in [`result.json`](result.json).

## Result (cloud)
First run (merge of #199): skipped with a warning, "Google Cloud CLI 591.0.0 on the runner has no `gcloud storage rsync --storage-class` yet (added in 595.0.0); nothing was created". Fixed forward in the next PR (see above).

Passed on the merge of #200, with CLI 595.0.0 fetched for the run: "rsync --storage-class=NEARLINE (gcloud 595.0.0)
archived 15 closed POS store-days straight into NEARLINE over 2 nights in 5s: night 1 copied 12, night 2 copied 3 and
skipped 12 (generations unchanged); every object matches the local MD5. Plain rsync landed 12 objects in STANDARD: 12
rewrites saved". The bucket was deleted cleanly.
