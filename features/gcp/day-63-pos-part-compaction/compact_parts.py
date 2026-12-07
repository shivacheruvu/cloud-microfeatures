"""Day 63 (Google Cloud): compact POS micro-batch part files into one daily file per store with Cloud Storage's
**compose with deleteSourceObjects** (Cloud Storage release notes, 2026-06-17): "When creating composite objects, you
can delete the temporary source objects as part of the composition process."

  python compact_parts.py            # local: build the parts and the compaction plan, write result.json
  python compact_parts.py --cloud    # GitHub Actions: run it on a short-lived bucket with soft delete on

The story: every 3 hours each store's till uploads a POS micro-batch (`pos/date=D/store=S/part-HH.csv`; part-00
carries the CSV header), so a day lands as 8 small parts per store. Downstream wants one file per store per day.
Compose concatenates up to 32 parts into one object in a single call, but the old way then had to delete each part,
and in a bucket with soft delete on (the default) every deleted part stays as a billed soft-deleted copy for the
retention window. With `deleteSourceObjects: true` the parts are hard deleted by the compose call itself: no extra
calls, no soft-deleted copies (the bytes live on in the composite).

The cloud run does both, side by side, in one short-lived bucket (soft delete 7 days, the minimum non-zero value):
2026-12-05 the old way (compose, then 8 deletes per store), 2026-12-06 the new way (one compose per store). Every
compose pins each source's generation (`objectPreconditions.ifGenerationMatch`) so only the uploaded parts are joined.
It then requires: the live objects are exactly the 6 daily files, each with the size and CRC32C of the local
concatenation; and the soft-deleted objects are exactly the 24 old-way parts and none of the new-way parts.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
OLD_DAY, NEW_DAY = "2026-12-05", "2026-12-06"
STORES = ["chi01", "chi02", "chi03"]
HOURS = [f"{h:02d}" for h in range(0, 24, 3)]                         # 8 micro-batches per store per day
SKUS = [("0001", "bananas 1 lb", 0.69), ("0002", "whole milk 1 gal", 3.89), ("0003", "sourdough loaf", 4.99),
        ("0004", "eggs dozen", 3.29), ("0005", "baby spinach 5 oz", 3.49), ("0006", "cheddar 8 oz", 4.29),
        ("0007", "gala apples 3 lb", 4.79)]
HEADER = "ts,store,sku,description,qty,unit_price\n"
SOFT_DELETE_SECONDS = 7 * 24 * 3600
PREFIX = "cmf-d63-"
API = "https://storage.googleapis.com/storage/v1"
UPLOAD = "https://storage.googleapis.com/upload/storage/v1"
TITLE = "Google Cloud day 63"


# ---- the parts and the plan (local, deterministic) -------------------------------------------------------------

def part(day: str, si: int, hi: int) -> bytes:
    d = int(day[-2:])
    rows = []
    for k in range(2 + (d + si + hi) % 3):
        sku, desc, price = SKUS[(d + 2 * si + 3 * hi + k) % len(SKUS)]
        rows.append(f"{day}T{HOURS[hi]}:{10 + 7 * k:02d}:00,{STORES[si]},{sku},{desc},{1 + (d + si + k) % 4},{price:.2f}")
    return ((HEADER if hi == 0 else "") + "\n".join(rows) + "\n").encode()


def part_name(day: str, store: str, hour: str) -> str:
    return f"pos/date={day}/store={store}/part-{hour}.csv"


def daily_name(day: str, store: str) -> str:
    return f"pos-daily/date={day}/store={store}.csv"


def files() -> dict[str, bytes]:
    return {part_name(d, s, h): part(d, si, hi)
            for d in (OLD_DAY, NEW_DAY) for si, s in enumerate(STORES) for hi, h in enumerate(HOURS)}


def plan() -> dict:
    f = files()
    composites = {}
    for d in (OLD_DAY, NEW_DAY):
        for s in STORES:
            srcs = [part_name(d, s, h) for h in HOURS]
            composites[daily_name(d, s)] = {"day": d, "sources": srcs, "data": b"".join(f[n] for n in srcs)}
    return {"files": f, "composites": composites,
            "soft_deleted": sorted(n for n in f if f"date={OLD_DAY}/" in n)}


_CRC_TABLE = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0x82F63B78 if _c & 1 else _c >> 1
    _CRC_TABLE.append(_c)


def crc32c(data: bytes) -> int:
    c = 0xFFFFFFFF
    for b in data:
        c = _CRC_TABLE[(c ^ b) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF


def crc32c_b64(data: bytes) -> str:
    """Cloud Storage's crc32c field: base64 of the big-endian checksum."""
    return base64.b64encode(crc32c(data).to_bytes(4, "big")).decode()


def csv_rows(data: bytes) -> int:
    return sum(1 for line in data.decode().splitlines() if line and not line.startswith("ts,"))


def summarise(p: dict | None = None) -> dict:
    p = p or plan()
    per_store = len(HOURS)
    old_parts = [n for n in p["files"] if f"date={OLD_DAY}/" in n]
    return {
        "stores": len(STORES), "parts_per_store_per_day": per_store, "parts_uploaded": len(p["files"]),
        "daily_files": len(p["composites"]),
        "old_way": {"day": OLD_DAY, "compose_calls": len(STORES), "delete_calls": len(old_parts),
                    "calls": len(STORES) + len(old_parts), "soft_deleted_parts": len(p["soft_deleted"]),
                    "soft_deleted_bytes": sum(len(p["files"][n]) for n in p["soft_deleted"])},
        "new_way": {"day": NEW_DAY, "compose_calls": len(STORES), "delete_calls": 0, "calls": len(STORES),
                    "soft_deleted_parts": 0, "soft_deleted_bytes": 0},
        "daily": [{"object": n, "parts": len(c["sources"]), "bytes": len(c["data"]), "pos_rows": csv_rows(c["data"]),
                   "crc32c": crc32c_b64(c["data"])} for n, c in sorted(p["composites"].items())],
        "pos_rows": sum(csv_rows(b) for b in p["files"].values()),
        "soft_delete_days": SOFT_DELETE_SECONDS // 86400,
    }


# ---- cloud (Cloud Storage JSON API with the runner's gcloud token) --------------------------------------------

class GcsError(Exception):
    pass


def error_text(out: bytes) -> str:
    try:
        return json.loads(out)["error"]["message"][:300]
    except Exception:  # noqa: BLE001
        return out[:300].decode(errors="replace")


def _token() -> str:
    return subprocess.run(["gcloud", "auth", "print-access-token"], check=True, capture_output=True,
                          text=True).stdout.strip()


def http(method: str, url: str, body: bytes | None = None, ctype: str = "application/json") -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Authorization": f"Bearer {_token()}", "Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def q(name: str) -> str:
    return urllib.parse.quote(name, safe="")


class Gcs:
    """The JSON API calls this day needs. `transport` is swapped for a fake in the local test."""

    def __init__(self, project: str, transport=None):
        self.project, self.t = project, transport or http

    def call(self, method, url, body=None, ok=(200,), ctype="application/json"):
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        s, out = self.t(method, url, data, ctype)
        if s not in ok:
            where = url.split("?")[0].split("/storage/v1/")[-1]
            raise GcsError(f"{method} {where} -> HTTP {s}: {error_text(out)}")
        return json.loads(out) if out and out.strip() else {}

    def create_bucket(self, bucket: str, location: str) -> dict:
        return self.call("POST", f"{API}/b?project={q(self.project)}", {
            "name": bucket, "location": location, "storageClass": "STANDARD",
            "iamConfiguration": {"uniformBucketLevelAccess": {"enabled": True}, "publicAccessPrevention": "enforced"},
            "softDeletePolicy": {"retentionDurationSeconds": str(SOFT_DELETE_SECONDS)},
            "labels": {"app": "cloud-microfeatures", "day": "63"}})

    def upload(self, bucket: str, name: str, data: bytes) -> dict:
        return self.call("POST", f"{UPLOAD}/b/{bucket}/o?uploadType=media&name={q(name)}", data, ctype="text/csv")

    def compose(self, bucket: str, dest: str, sources: list[tuple[str, str]], delete_sources: bool) -> dict:
        """POST b/{bucket}/o/{dest}/compose; each source pinned to the generation we uploaded."""
        body = {"kind": "storage#composeRequest",
                "sourceObjects": [{"name": n, "objectPreconditions": {"ifGenerationMatch": g}} for n, g in sources],
                "destination": {"contentType": "text/csv"}}
        if delete_sources:
            body["deleteSourceObjects"] = True
        return self.call("POST", f"{API}/b/{bucket}/o/{q(dest)}/compose", body)

    def objects(self, bucket: str, soft_deleted: bool = False) -> list[dict]:
        items, token = [], ""
        while True:
            url = f"{API}/b/{bucket}/o?maxResults=1000" + ("&softDeleted=true" if soft_deleted else "")
            r = self.call("GET", url + (f"&pageToken={token}" if token else ""))
            items += r.get("items") or []
            token = r.get("nextPageToken")
            if not token:
                return items

    def delete_object(self, bucket: str, name: str) -> None:
        self.call("DELETE", f"{API}/b/{bucket}/o/{q(name)}", ok=(200, 204, 404))

    def delete_bucket(self, bucket: str) -> None:
        self.call("DELETE", f"{API}/b/{bucket}", ok=(200, 204, 404))

    def buckets(self, prefix: str) -> list[str]:
        r = self.call("GET", f"{API}/b?project={q(self.project)}&prefix={prefix}&maxResults=100")
        return [b["name"] for b in r.get("items") or []]


def teardown(g: Gcs, bucket: str) -> bool:
    """Live objects one by one, then the bucket (its few soft-deleted bytes expire with it). Never raises."""
    try:
        for it in g.objects(bucket):
            g.delete_object(bucket, it["name"])
        g.delete_bucket(bucket)
        return True
    except GcsError as e:
        print(f"::warning title={TITLE} cleanup::{redact(str(e), bucket)}")
        return False


def redact(text: str, bucket: str = "") -> str:
    project = os.environ.get("GCP_PROJECT_ID", "")
    if project:
        text = text.replace(project, "<project>")
    if bucket:
        text = text.replace(bucket, "<bucket>")
    text = re.sub(r"cmf-d63-[a-z0-9-]+", "<bucket>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<account>", text)
    return re.sub(r"\b\d{6,}\b", "<number>", text)


def compare(p: dict, live: list[dict], soft: list[dict]) -> list[str]:
    errors = []
    got = {o["name"]: (int(o.get("size", 0)), o.get("crc32c", ""), int(o.get("componentCount", 0))) for o in live}
    want = {n: (len(c["data"]), crc32c_b64(c["data"]), len(c["sources"])) for n, c in p["composites"].items()}
    if set(got) != set(want):
        errors.append(f"live objects {len(got)} != {len(want)} daily files: extra {sorted(set(got) - set(want))[:2]}, "
                      f"missing {sorted(set(want) - set(got))[:2]}")
    bad = sorted(n for n in set(got) & set(want) if got[n] != want[n])
    if bad:
        errors.append(f"{len(bad)} daily files differ from the local concatenation (size, CRC32C, components), "
                      f"e.g. {bad[0]}: {got[bad[0]]} != {want[bad[0]]}")
    soft_names = sorted({o["name"] for o in soft})
    if soft_names != p["soft_deleted"]:
        new_left = [n for n in soft_names if f"date={NEW_DAY}/" in n]
        errors.append(f"soft-deleted objects {len(soft_names)} != {len(p['soft_deleted'])} old-way parts"
                      + (f"; {len(new_left)} new-way parts were soft deleted, e.g. {new_left[0]}" if new_left else ""))
    return errors


def run_cloud(g: Gcs, location: str, bucket: str | None = None) -> int:
    p = plan()
    s = summarise(p)
    for old in g.buckets(PREFIX):                     # an interrupted earlier run
        teardown(g, old)
    bucket = bucket or PREFIX + uuid.uuid4().hex[:12]
    try:
        g.create_bucket(bucket, location)
        gens = {}
        for name, data in p["files"].items():
            gens[name] = str(g.upload(bucket, name, data)["generation"])
        calls = {OLD_DAY: 0, NEW_DAY: 0}
        t0 = time.time()
        for dest, c in sorted(p["composites"].items()):
            new = c["day"] == NEW_DAY
            g.compose(bucket, dest, [(n, gens[n]) for n in c["sources"]], delete_sources=new)
            calls[c["day"]] += 1
            if not new:                               # the old way: delete each part afterwards
                for n in c["sources"]:
                    g.delete_object(bucket, n)
                    calls[c["day"]] += 1
        secs = time.time() - t0
        errors = compare(p, g.objects(bucket), g.objects(bucket, soft_deleted=True))
        if errors:
            print(f"::error title={TITLE} differs from the plan::{redact('; '.join(errors), bucket)[:900]}")
            return 1
        o, n = s["old_way"], s["new_way"]
        print(f"::notice title={TITLE}::{s['parts_uploaded']} POS micro-batch parts compacted into "
              f"{s['daily_files']} daily store files in {secs:.0f}s, each equal to the local concatenation (size, "
              f"CRC32C, {s['parts_per_store_per_day']} components). Old way ({OLD_DAY}): {calls[OLD_DAY]} calls, "
              f"{o['soft_deleted_parts']} parts ({o['soft_deleted_bytes']} bytes) left soft-deleted for "
              f"{s['soft_delete_days']} days. compose with deleteSourceObjects ({NEW_DAY}): {calls[NEW_DAY]} calls, "
              f"0 soft-deleted parts")
        return 0
    except GcsError as e:
        print(f"::error title={TITLE} failed::{redact(str(e), bucket)[:700]}")
        return 1
    finally:
        teardown(g, bucket)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cloud":
        raise SystemExit(run_cloud(Gcs(os.environ["GCP_PROJECT_ID"]), os.environ.get("GCP_REGION", "us-central1")))
    summary = summarise()
    (HERE / "result.json").write_text(json.dumps(
        {"engine": "Python plan (local) / Cloud Storage JSON API objects.compose with deleteSourceObjects (cloud)",
         **summary}, indent=2) + "\n")
    print(json.dumps(summary, indent=1))
