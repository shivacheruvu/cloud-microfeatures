# Day 63 · Google Cloud · Compact POS micro-batches into daily files, sources gone in the same call

**New platform feature:** **delete source objects during composition** in Cloud Storage (2026-06-17): "When creating
composite objects, you can delete the temporary source objects as part of the composition process." From the
[Cloud Storage release notes](https://docs.cloud.google.com/storage/docs/release-notes) (also on the
[Google Cloud release notes](https://cloud.google.com/release-notes)); docs:
[Compose objects](https://docs.cloud.google.com/storage/docs/composing-objects) and
[Objects: compose](https://docs.cloud.google.com/storage/docs/json_api/v1/objects/compose) (`deleteSourceObjects` in
the request body; `gcloud storage objects compose ... --delete-source-objects`). Runs on a free-tier-sized bucket.

## What it does
Every 3 hours each store's till drops a POS micro-batch, so a day lands as 8 small parts per store
(`pos/date=D/store=S/part-HH.csv`, header only in `part-00`). Downstream wants one file per store per day
(`pos-daily/date=D/store=S.csv`). [`compact_parts.py`](compact_parts.py) builds the parts and the plan locally, and in
the cloud run:

1. creates a short-lived bucket with **soft delete on** (7 days, the smallest non-zero window; it is on by default in
   real buckets) and uploads 48 parts (3 stores x 8 parts x 2 days), keeping each part's generation;
2. **2026-12-05, the old way:** one `compose` per store, then a `DELETE` per part: 27 calls;
3. **2026-12-06, the new way:** one `compose` per store with `"deleteSourceObjects": true`: 3 calls.
   Every compose pins its sources with `objectPreconditions.ifGenerationMatch`, so only the parts that were uploaded
   get joined (and deleted);
4. requires the live objects to be exactly the 6 daily files, each with the size, CRC32C and component count of the
   local concatenation, and the soft-deleted listing (`objects.list?softDeleted=true`) to be exactly the 24 old-way
   parts: none of the new-way parts;
5. deletes the bucket.

## Why it matters
Compaction by compose is cheap (no data passes through the client), but deleting the parts afterwards cost a call
each, could fail half-way, and in a soft-delete bucket left every part behind as a billed soft-deleted copy for the
whole retention window (plus early-deletion fees in Nearline/Coldline). With `deleteSourceObjects` the parts are hard
deleted by the compose call: per store-day 1 call instead of 9, and no soft-deleted copies, because the bytes live on
in the composite.

## How to run
```bash
python features/gcp/day-63-pos-part-compaction/compact_parts.py        # local plan, writes result.json
pytest -q tests/test_day63_gcp_compose_delete_sources.py               # fake JSON API with soft delete, no credentials
bash features/gcp/day-63-pos-part-compaction/cloud.sh                  # GitHub Actions (keyless)
```

## Cost
48 objects of about 150 bytes for a few seconds and about 90 Cloud Storage operations per run, plus ~4 KB of
soft-deleted parts retained for 7 days: effectively $0.00.

## Result (local plan)
| | Day | Calls | Parts left soft-deleted |
|---|---|---|---|
| compose, then delete each part | 2026-12-05 | 27 (3 + 24) | 24 (3928 bytes, 7 days) |
| compose with `deleteSourceObjects` | 2026-12-06 | 3 | 0 |

| Daily file | Parts | Bytes | POS rows | CRC32C |
|---|---|---|---|---|
| `pos-daily/date=2026-12-05/store=chi01.csv` | 8 | 1311 | 24 | `E+uBRQ==` |
| `pos-daily/date=2026-12-05/store=chi02.csv` | 8 | 1254 | 23 | `8pGVYw==` |
| `pos-daily/date=2026-12-05/store=chi03.csv` | 8 | 1363 | 25 | `Zsg+Yw==` |
| `pos-daily/date=2026-12-06/store=chi01.csv` | 8 | 1260 | 23 | `sJYv3w==` |
| `pos-daily/date=2026-12-06/store=chi02.csv` | 8 | 1358 | 25 | `uGZcNA==` |
| `pos-daily/date=2026-12-06/store=chi03.csv` | 8 | 1310 | 24 | `AM5Djw==` |

## Result (cloud, first run 2026-12-06)
Passed on the merge of #195: "48 POS micro-batch parts compacted into 6 daily store files in 14s, each equal to the
local concatenation (size, CRC32C, 8 components). Old way (2026-12-05): 27 calls, 24 parts (3928 bytes) left
soft-deleted for 7 days. compose with deleteSourceObjects (2026-12-06): 3 calls, 0 soft-deleted parts". The bucket was
deleted cleanly.
