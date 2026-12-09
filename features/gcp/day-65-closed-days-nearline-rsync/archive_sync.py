"""Day 65 (Google Cloud): archive closed POS days straight into Nearline with the new **`--storage-class` flag for
`gcloud storage rsync`** (Google Cloud CLI 595.0.0, 2026-12-08): "Added --storage-class flag to gcloud storage rsync
to specify the storage class of destination objects."

  python archive_sync.py            # local: build the closed-day files and the sync plan, write result.json
  python archive_sync.py --cloud    # GitHub Actions: run both syncs on a short-lived bucket

The story: once a store day is closed, its POS file never changes and is read only for audits, so it belongs in
Nearline, not Standard. The nightly job mirrors the local `pos-closed/` folder to the bucket with `rsync`. Before
595.0.0 rsync always wrote the bucket's default class (Standard), so a second pass had to rewrite every new object
into Nearline (`gcloud storage objects update --storage-class`), one rewrite per object, or the bucket's default class
had to change for everything. Now rsync writes Nearline directly.

The cloud run, in one short-lived Standard bucket (soft delete off):
  1. night 1: 4 closed days x 3 stores = 12 files; `rsync --storage-class=NEARLINE` into `archive/`, and the old way
     (plain `rsync`) into `archive-old/` for comparison;
  2. night 2: 2026-12-05 closes (3 more files); the same `rsync --storage-class=NEARLINE` again;
  3. requires: `archive/` holds exactly the 15 files, all NEARLINE, each with the local MD5 and size; the 12 night-1
     objects kept their generation (rsync skipped them, nothing rewritten); `archive-old/` holds 12 STANDARD objects
     (the rewrites the flag saves);
  4. deletes the bucket (and leftovers of an interrupted earlier run first).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
STORES = ["chi01", "chi02", "chi03"]
NIGHT1_DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
NIGHT2_DAYS = ["2026-12-05"]
SKUS = [("0001", "bananas 1 lb", 0.69), ("0002", "whole milk 1 gal", 3.89), ("0003", "sourdough loaf", 4.99),
        ("0004", "eggs dozen", 3.29), ("0005", "baby spinach 5 oz", 3.49), ("0006", "cheddar 8 oz", 4.29)]
HEADER = "day,store,sku,description,qty,sales\n"
ARCHIVE_CLASS = "NEARLINE"
BUCKET_CLASS = "STANDARD"
PREFIX = "cmf-d65-"
TITLE = "Google Cloud day 65"
MTIME = 1764900000                                    # fixed mtime: a closed file never changes


# ---- the closed-day files and the plan (local, deterministic) --------------------------------------------------

def day_file(day: str, store: str) -> bytes:
    """One closed store day: per-SKU totals, deterministic."""
    d, s = int(day[-2:]), STORES.index(store) + 1
    lines = [HEADER]
    for i, (sku, desc, price) in enumerate(SKUS):
        qty = (d * 7 + s * 5 + i * 3) % 23 + 4
        lines.append(f"{day},{store},{sku},{desc},{qty},{qty * price:.2f}\n")
    return "".join(lines).encode()


def rel(day: str, store: str) -> str:
    return f"date={day}/store={store}.csv"


def files(days: list[str]) -> dict[str, bytes]:
    return {rel(d, s): day_file(d, s) for d in days for s in STORES}


def md5_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data).digest()).decode()


def plan() -> dict:
    n1, n2 = files(NIGHT1_DAYS), files(NIGHT2_DAYS)
    return {"night1": n1, "night2": n2, "all": {**n1, **n2}}


def summarise(p: dict | None = None) -> dict:
    p = p or plan()
    allf = p["all"]
    return {
        "stores": len(STORES),
        "bucket_default_class": BUCKET_CLASS,
        "archive_class": ARCHIVE_CLASS,
        "night1": {"closed_days": NIGHT1_DAYS, "files_copied": len(p["night1"])},
        "night2": {"closed_days": NIGHT2_DAYS, "files_copied": len(p["night2"]), "files_skipped": len(p["night1"])},
        "archive_objects": len(allf),
        "archive_bytes": sum(len(v) for v in allf.values()),
        "pos_rows": sum(v.decode().count("\n") - 1 for v in allf.values()),
        "old_way": {"objects_landed_standard": len(p["night1"]), "rewrites_needed": len(p["night1"])},
        "new_way": {"objects_landed_standard": 0, "rewrites_needed": 0},
        "files": [{"object": f"archive/{k}", "bytes": len(v), "md5": md5_b64(v)} for k, v in sorted(allf.items())],
    }


# ---- the cloud run ---------------------------------------------------------------------------------------------

class GcloudError(Exception):
    pass


def gcloud(args: list[str]) -> str:
    r = subprocess.run(["gcloud", *args, "--quiet"], capture_output=True, text=True)
    if r.returncode != 0:
        raise GcloudError(f"gcloud {' '.join(a for a in args[:3] if not a.startswith('gs://'))}: "
                          f"{(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout


def redact(text: str, bucket: str = "") -> str:
    proj = os.environ.get("GCP_PROJECT_ID", "")
    if proj:
        text = text.replace(proj, "<project>")
    if bucket:
        text = text.replace(bucket, "<bucket>")
    text = re.sub(r"cmf-d65-[a-z0-9-]+", "<bucket>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<email>", text)
    return re.sub(r"[0-9]{6,}", "<number>", text).replace("\n", " ")


def write_local(root: Path, fs: dict[str, bytes]) -> None:
    for name, data in fs.items():
        f = root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        os.utime(f, (MTIME, MTIME))


def list_objects(run, bucket: str, prefix: str) -> dict[str, dict]:
    out = run(["storage", "objects", "list", f"gs://{bucket}/{prefix}/**", "--raw", "--format=json"])
    items = json.loads(out or "[]")
    return {it["name"][len(prefix) + 1:]: it for it in items}


def has_flag(run) -> bool:
    return "--storage-class" in run(["storage", "rsync", "--help"])


def compare(p: dict, archive: dict, gens1: dict, old: dict) -> list[str]:
    errors = []
    want = p["all"]
    if set(archive) != set(want):
        errors.append(f"archive/ has {len(archive)} objects, want {len(want)}: extra {sorted(set(archive) - set(want))[:2]}"
                      f", missing {sorted(set(want) - set(archive))[:2]}")
    bad_class = sorted(k for k, it in archive.items() if it.get("storageClass") != ARCHIVE_CLASS)
    if bad_class:
        errors.append(f"{len(bad_class)} archive objects not {ARCHIVE_CLASS}, e.g. {bad_class[0]} is "
                      f"{archive[bad_class[0]].get('storageClass')}")
    bad_hash = sorted(k for k, it in archive.items() if k in want and (
        it.get("md5Hash") != md5_b64(want[k]) or int(it.get("size", -1)) != len(want[k])))
    if bad_hash:
        errors.append(f"{len(bad_hash)} archive objects differ from the local files (MD5/size), e.g. {bad_hash[0]}")
    rewritten = sorted(k for k, g in gens1.items() if k in archive and str(archive[k].get("generation")) != g)
    if rewritten:
        errors.append(f"night 2 rewrote {len(rewritten)} unchanged night-1 objects, e.g. {rewritten[0]}")
    if set(old) != set(p["night1"]):
        errors.append(f"archive-old/ has {len(old)} objects, want {len(p['night1'])}")
    if any(it.get("storageClass") != BUCKET_CLASS for it in old.values()):
        errors.append(f"plain rsync did not land in the bucket default {BUCKET_CLASS}")
    return errors


def leftovers(run) -> list[str]:
    out = run(["storage", "ls"])
    return [m for m in re.findall(r"gs://([a-z0-9._-]+)/?", out) if m.startswith(PREFIX)]


def teardown(run, bucket: str) -> None:
    try:
        run(["storage", "rm", "-r", f"gs://{bucket}"])
    except GcloudError as e:
        if "404" not in str(e) and "not found" not in str(e).lower():
            print(f"::warning title={TITLE} cleanup::{redact(str(e), bucket)[:500]}")


def run_cloud(run=gcloud, location: str = "us-central1", bucket: str | None = None) -> int:
    p = plan()
    s = summarise(p)
    version = re.search(r"Google Cloud SDK ([0-9.]+)", run(["version"]))
    version = version.group(1) if version else "unknown"
    if not has_flag(run):
        print(f"::warning title={TITLE} skipped::Google Cloud CLI {version} on the runner has no "
              f"`gcloud storage rsync --storage-class` yet (added in 595.0.0); nothing was created, retry next run")
        return 0
    for old in leftovers(run):
        teardown(run, old)
    bucket = bucket or PREFIX + uuid.uuid4().hex[:12]
    try:
        run(["storage", "buckets", "create", f"gs://{bucket}", f"--location={location}",
             f"--default-storage-class={BUCKET_CLASS}", "--soft-delete-duration=0", "--uniform-bucket-level-access"])
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "pos-closed"
            local.mkdir()
            write_local(local, p["night1"])
            t0 = time.time()
            run(["storage", "rsync", str(local), f"gs://{bucket}/archive", "--recursive",
                 f"--storage-class={ARCHIVE_CLASS}"])
            run(["storage", "rsync", str(local), f"gs://{bucket}/archive-old", "--recursive"])
            gens1 = {k: str(it.get("generation")) for k, it in list_objects(run, bucket, "archive").items()}
            write_local(local, p["night2"])                       # 2026-12-05 closes
            run(["storage", "rsync", str(local), f"gs://{bucket}/archive", "--recursive",
                 f"--storage-class={ARCHIVE_CLASS}"])
            secs = time.time() - t0
        archive = list_objects(run, bucket, "archive")
        old = list_objects(run, bucket, "archive-old")
        errors = compare(p, archive, gens1, old)
        if errors:
            print(f"::error title={TITLE} differs from the plan::{redact('; '.join(errors), bucket)[:900]}")
            return 1
        print(f"::notice title={TITLE}::rsync --storage-class={ARCHIVE_CLASS} (gcloud {version}) archived "
              f"{s['archive_objects']} closed POS store-days straight into {ARCHIVE_CLASS} over 2 nights in "
              f"{secs:.0f}s: night 1 copied {s['night1']['files_copied']}, night 2 copied "
              f"{s['night2']['files_copied']} and skipped {s['night2']['files_skipped']} (generations unchanged); "
              f"every object matches the local MD5. Plain rsync landed {s['old_way']['objects_landed_standard']} "
              f"objects in {BUCKET_CLASS}: {s['old_way']['rewrites_needed']} rewrites saved")
        return 0
    except GcloudError as e:
        print(f"::error title={TITLE} failed::{redact(str(e), bucket)[:700]}")
        return 1
    finally:
        teardown(run, bucket)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cloud":
        raise SystemExit(run_cloud(location=os.environ.get("GCP_REGION", "us-central1")))
    summary = summarise()
    (HERE / "result.json").write_text(json.dumps(
        {"engine": "Python plan (local) / gcloud storage rsync --storage-class (cloud)", **summary}, indent=2) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "files"}, indent=1))
