# Day 62 · Google Cloud · Retire expired POS landing days with one recursive folder delete

**New platform feature:** **recursive folder delete in Cloud Storage** (`folders.deleteRecursive`, 2026-11-20): "In
hierarchical namespace buckets, the JSON API `folders.deleteRecursive` method deletes a non-empty folder and its
contents in one long-running operation." From the
[Cloud Storage release notes](https://docs.cloud.google.com/storage/docs/release-notes) (also on the
[Google Cloud release notes](https://cloud.google.com/release-notes)); docs:
[Folders: delete](https://docs.cloud.google.com/storage/docs/folders-overview#delete). Runs on a free-tier-sized bucket.

## What it does
Three stores land their daily POS export in a bucket with hierarchical namespace:

```
pos/_retention.json                         keep_days = 4
pos/date=2026-11-28/_SUCCESS
pos/date=2026-11-28/store=chi01/part-000.csv
...                                         7 days x 3 stores = 29 objects in 29 folders
```

On 2026-12-04 the zone keeps 4 days, so 2026-11-28, 11-29 and 11-30 are past retention.
[`retire_folders.py`](retire_folders.py) builds the tree and the plan locally, and in the cloud run:

1. creates a short-lived bucket (`hierarchicalNamespace.enabled`, uniform access, soft delete off), uploads the 29
   objects and checks the 29 folders the service created equal the plan;
2. retires each expired day with **one call**:
   `POST storage/v1/b/BUCKET/folders/pos%2Fdate%3D2026-11-28%2F/deleteRecursive`, then polls the returned
   long-running operation (`GET storage/v1/b/BUCKET/operations/ID`) until `done`, with no `error`;
3. lists what is left and requires every object's name, size and MD5, and the folder list, to equal the plan;
4. deletes the bucket (one more `deleteRecursive` on `pos/`, then the bucket).

## Why it matters
Retiring a day used to mean listing it, deleting each object, then deleting each folder deepest first, because
hierarchical-namespace folders are real resources that don't vanish when they empty out. Here that is 8 calls per day,
24 for three days, and a partial failure leaves half a day behind. With `deleteRecursive` it's 3 calls and the service
walks the tree. (The operation is not atomic: if it fails part-way, the remaining objects stay, which is why the run
checks the listing afterwards rather than trusting the call.)

## How to run
```bash
python features/gcp/day-62-landing-folder-retention/retire_folders.py      # local plan, writes result.json
pytest -q tests/test_day62_gcp_folder_delete_recursive.py                 # fake HNS JSON API, no credentials
bash features/gcp/day-62-landing-folder-retention/cloud.sh                # GitHub Actions (keyless)
```

## Cost
29 objects of under 100 bytes for a few seconds and about 50 Cloud Storage operations per run: effectively $0.00
(Class A/B operations are fractions of a cent per thousand; soft delete is off, so no retained bytes).

## Result (local plan)
| Day folder | Objects | Subfolders | POS rows | Calls before | Calls now |
|---|---|---|---|---|---|
| `pos/date=2026-11-28/` | 4 | 3 | 12 | 8 | 1 |
| `pos/date=2026-11-29/` | 4 | 3 | 12 | 8 | 1 |
| `pos/date=2026-11-30/` | 4 | 3 | 12 | 8 | 1 |
| **Total retired** | **12** | **9 (+3 day folders)** | **36** | **24** | **3** |

Left after retention: **17 objects in 17 folders** (2026-12-01 to 12-04, 48 POS rows, plus `_retention.json`).
