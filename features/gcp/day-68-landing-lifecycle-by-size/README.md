# Day 68 · Google Cloud · Landing-bucket lifecycle rules by object size

**New platform feature:** **Cloud Storage lifecycle conditions `sizeAboveBytes` and `sizeBelowBytes`**: a lifecycle
rule can now act only on objects larger than, or smaller than, a byte count (data bytes only, strict comparisons,
both together for a range, up to 5 TiB). Announced in the
[Cloud Storage release notes](https://docs.cloud.google.com/storage/docs/release-notes) on **2026-07-20**.
Reference: [Object Lifecycle Management](https://docs.cloud.google.com/storage/docs/lifecycle).

## What it does
The grocery landing bucket holds three kinds of objects, and each needs a rule that age and name alone can't express
([`lifecycle.json`](lifecycle.json), set and checked by [`lifecycle_by_size.py`](lifecycle_by_size.py)):

| Rule | Condition | Action | Why size matters |
|---|---|---|---|
| broken scan exports | `scans/*.csv`, age 1 day, **`sizeBelowBytes: 64`** | Delete | an aborted ANTeater export is empty or cut off inside its header; an age-only rule would delete the good exports too |
| large snapshots | `snapshots/`, age 30, STANDARD, **`sizeAboveBytes: 131072`** | SetStorageClass NEARLINE | for small objects the per-object transition charge outweighs the storage saved |
| web-size photos | `images/`, age 90, STANDARD, **`sizeAboveBytes: 16384` + `sizeBelowBytes: 262144`** | SetStorageClass COLDLINE | icons stay hot (every page), originals stay Standard for re-processing: one rule, a size range |

**Local:** 21 deterministic landing objects (9 scan exports, 5 Open Food Facts snapshot placeholders, 7 photo
placeholders, ~1.4 MB), sized around the thresholds, including four objects of exactly 64 B, 16 KiB, 128 KiB and
256 KiB that the strict comparisons leave alone. A small evaluator applies the rules (age assumed met) with and
without the size conditions.

**Cloud:** [`cloud.sh`](cloud.sh) creates a short-lived Standard bucket (soft delete off), uploads the 21 objects,
sets the three rules through the JSON API and requires: the rules come back with every condition as sent; the
service's object sizes and MD5s equal local, so each rule's selection (computed from the service's sizes and the
stored rules) equals the plan; and the documented limits are enforced (a size condition on
`AbortIncompleteMultipartUpload`, and a value above 5 TiB, are refused; if accepted, that's a warning). Lifecycle
actions are asynchronous and every rule needs an age of at least a day, so the run does **not** wait for deletions or
transitions; it checks the configuration and the selection. The bucket is deleted at the end.

## Why it matters
Before these conditions, "delete the broken exports" meant a scheduled job listing the bucket, and "don't pay a
transition charge on a 2 KB object" meant splitting objects into prefixes by size at write time. Now both are one
lifecycle rule the service runs for free.

## How to run
```bash
python features/gcp/day-68-landing-lifecycle-by-size/lifecycle_by_size.py   # local plan, writes result.json + lifecycle.json
pytest -q tests/test_day68_gcp_lifecycle_by_size.py
GCP_PROJECT_ID=... bash features/gcp/day-68-landing-lifecycle-by-size/cloud.sh
```

## Cost
~1.4 MB stored for a few seconds and ~30 JSON API calls (class A/B operations): well under $0.01. Lifecycle rules
themselves are free; nothing is kept.

## Result (local plan)
| Rule | Selected | Age-only rule would select |
|---|---|---|
| delete broken scan exports (< 64 B) | **2** (empty, cut at 31 B) | 9, including **6 good exports** |
| snapshots > 128 KiB to Nearline | **2** (140 KB, 260 KB) | 5 |
| photos 16-256 KiB to Coldline | **2** (40 KB, 200 KB) | 7 |

The size conditions avoid **8 pointless small-object transitions** and keep all good exports; the four objects
exactly on a threshold (64 B, 16 KiB, 128 KiB, 256 KiB) are not selected.

**Cloud (2026-12-11, merge of #209): ran and matched.** The rules were stored unchanged, the 21 objects' sizes and
MD5s equal local, and each rule selects the planned 2 / 2 / 2 objects from the service's own sizes. A size condition
on `AbortIncompleteMultipartUpload` was refused ("age_days, matches_prefix, and matches_suffix conditions are the
only ones allowed") and `sizeAboveBytes` above 5 TiB was refused ("cannot exceed GCS maximum object size limit").
