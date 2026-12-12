"""Day 68 (Google Cloud): lifecycle rules for the grocery landing bucket that look at **object size**, with the
Cloud Storage lifecycle conditions `sizeAboveBytes` and `sizeBelowBytes` (Cloud Storage release notes, 2026-07-20).
Both are strict (larger than / smaller than), count data bytes only, and can be combined in one rule as a range.

  python lifecycle_by_size.py            # local: build the landing objects and the plan, write result.json
  python lifecycle_by_size.py --cloud    # GitHub Actions: set the rules on a short-lived bucket and check them

The landing bucket holds three kinds of objects, and each needs a rule that age and name alone can't express:
  * scans/      ANTeater scan exports (CSV). An aborted export is empty or cut off before its header ends. Delete
                exports smaller than 64 bytes after a day; an age-only rule would delete the good exports too.
  * snapshots/  Open Food Facts product snapshots. Move them to Nearline after 30 days, but only when larger than
                128 KiB: for small objects the per-object transition charge outweighs the storage saved.
  * images/     product photos. Web-size photos (16 KiB < size < 256 KiB) go to Coldline after 90 days; icons stay
                hot (served on every page), and originals stay Standard for re-processing. One rule, both conditions.

Sizes are chosen around the thresholds, including objects of exactly 64 B, 128 KiB, 16 KiB and 256 KiB, which the
strict comparisons leave alone.

Lifecycle actions run asynchronously (a new configuration can take up to 24 hours to apply, and every rule here
needs an age of at least a day), so the cloud run doesn't wait for deletions. It checks what can be checked in a
few seconds: the service accepts the size conditions and stores them unchanged, the sizes the service reports for
the 21 uploaded objects equal local (so the rules will select exactly the planned objects), and the documented
limits are enforced (size conditions refused on AbortIncompleteMultipartUpload; values above 5 TiB refused).
The bucket is deleted at the end (soft delete off), and leftovers of an interrupted run are deleted first.
"""
from __future__ import annotations

import base64
import hashlib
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
PREFIX = "cmf-d68-"
API = "https://storage.googleapis.com/storage/v1"
UPLOAD = "https://storage.googleapis.com/upload/storage/v1"
TITLE = "Google Cloud day 68"
KIB = 1024
TIB5 = 5 * 1024 ** 4

RULES = [
    {"action": {"type": "Delete"},
     "condition": {"age": 1, "matchesPrefix": ["scans/"], "matchesSuffix": [".csv"], "sizeBelowBytes": 64}},
    {"action": {"type": "SetStorageClass", "storageClass": "NEARLINE"},
     "condition": {"age": 30, "matchesPrefix": ["snapshots/"], "matchesStorageClass": ["STANDARD"],
                   "sizeAboveBytes": 128 * KIB}},
    {"action": {"type": "SetStorageClass", "storageClass": "COLDLINE"},
     "condition": {"age": 90, "matchesPrefix": ["images/"], "matchesStorageClass": ["STANDARD"],
                   "sizeAboveBytes": 16 * KIB, "sizeBelowBytes": 256 * KIB}},
]
RULE_NAMES = ["delete broken scan exports", "large snapshots to Nearline", "web-size photos to Coldline"]

HEADER = "scan_id,store,sku,description,qty,unit_price,scanned_at\n"
SKUS = [("0001", "bananas 1 lb", 0.69), ("0002", "whole milk 1 gal", 3.89), ("0003", "sourdough loaf", 4.99),
        ("0004", "eggs dozen", 3.29), ("0005", "baby spinach 5 oz", 3.49), ("0006", "cheddar 8 oz", 4.29)]


# ---- the landing objects (deterministic) --------------------------------------------------------------------

def scan_csv(day: int, store: int, rows: int) -> bytes:
    lines = [HEADER]
    for k in range(rows):
        sku, desc, price = SKUS[(day + 2 * store + k) % len(SKUS)]
        lines.append(f"s{day:02d}{store}{k:03d},chi0{store},{sku},{desc},{1 + (day + k) % 3},{price:.2f},"
                     f"2026-12-{day:02d}T{8 + k % 12:02d}:{(7 * k) % 60:02d}:00\n")
    return "".join(lines).encode()


def blob(name: str, size: int) -> bytes:
    """Deterministic bytes of an exact size (placeholders for snapshots and photos)."""
    out, i = bytearray(), 0
    while len(out) < size:
        out += hashlib.sha256(f"{name}:{i}".encode()).digest()
        i += 1
    return bytes(out[:size])


def files() -> dict[str, bytes]:
    f: dict[str, bytes] = {}
    for day in (5, 6, 7):
        for store in (1, 2):
            f[f"scans/2026-12-{day:02d}/chi0{store}.csv"] = scan_csv(day, store, 3 + (day + store) % 4)
    f["scans/2026-12-07/chi03.csv"] = b""                                   # export aborted before any byte
    f["scans/2026-12-06/chi03.csv"] = HEADER.encode()[:31]                  # cut off inside the header
    f["scans/2026-12-05/chi03.csv"] = (HEADER + "x" * 64).encode()[:64]      # exactly 64 B: not "below 64"
    for name, size in (("off-2026-12-01.jsonl", 2_000), ("off-2026-12-02.jsonl", 98_000),
                       ("off-2026-12-03.jsonl", 128 * KIB), ("off-2026-12-04.jsonl", 140_000),
                       ("off-2026-12-05.jsonl", 260_000)):
        f[f"snapshots/{name}"] = blob(name, size)
    for name, size in (("icon-0001.png", 3_000), ("icon-0002.png", 15_000), ("photo-0003.jpg", 16 * KIB),
                       ("photo-0004.jpg", 40_000), ("photo-0005.jpg", 200_000), ("photo-0006.jpg", 256 * KIB),
                       ("original-0007.jpg", 300_000)):
        f[f"images/{name}"] = blob(name, size)
    return dict(sorted(f.items()))


def content_type(name: str) -> str:
    return {"csv": "text/csv", "jsonl": "application/x-ndjson", "png": "image/png", "jpg": "image/jpeg"}[
        name.rsplit(".", 1)[-1]]


# ---- rule evaluation (what each rule selects once objects are old enough) -----------------------------------

def matches(cond: dict, name: str, size: int, storage_class: str = "STANDARD", sizes: bool = True) -> bool:
    """Every condition in a rule must hold (age is assumed met). sizes=False drops the size conditions."""
    if "matchesPrefix" in cond and not any(name.startswith(p) for p in cond["matchesPrefix"]):
        return False
    if "matchesSuffix" in cond and not any(name.endswith(s) for s in cond["matchesSuffix"]):
        return False
    if "matchesStorageClass" in cond and storage_class not in cond["matchesStorageClass"]:
        return False
    if sizes and "sizeAboveBytes" in cond and not size > int(cond["sizeAboveBytes"]):
        return False
    if sizes and "sizeBelowBytes" in cond and not size < int(cond["sizeBelowBytes"]):
        return False
    return True


def select(objects: dict[str, int], rules=RULES, sizes: bool = True) -> list[list[str]]:
    return [sorted(n for n, s in objects.items() if matches(r["condition"], n, s, sizes=sizes)) for r in rules]


def summarise() -> dict:
    f = files()
    sizes = {n: len(b) for n, b in f.items()}
    with_size, age_only = select(sizes), select(sizes, sizes=False)
    rules = []
    for name, r, w, a in zip(RULE_NAMES, RULES, with_size, age_only):
        c = r["condition"]
        rules.append({"rule": name, "action": r["action"].get("storageClass", r["action"]["type"]),
                      "size_above": c.get("sizeAboveBytes"), "size_below": c.get("sizeBelowBytes"),
                      "matched": len(w), "age_only_would_match": len(a), "objects": [n.split("/", 1)[1] for n in w]})
    good_scans_lost = len([n for n in age_only[0] if f[n].count(b"\n") >= 2])          # header + a full row
    return {
        "objects": len(f), "bytes": sum(sizes.values()),
        "by_prefix": {p: sum(n.startswith(p) for n in f) for p in ("scans/", "snapshots/", "images/")},
        "rules": rules,
        "boundary_objects_kept": sorted(n for n, s in sizes.items() if s in (64, 16 * KIB, 128 * KIB, 256 * KIB)),
        "age_only_good_scans_deleted": good_scans_lost,
        "small_transitions_avoided": (len(age_only[1]) - len(with_size[1])) + (len(age_only[2]) - len(with_size[2])),
    }


# ---- cloud (Cloud Storage JSON API with the runner's gcloud token) ----------------------------------------

class GcsError(Exception):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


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
            raise GcsError(f"{method} {where} -> HTTP {s}: {error_text(out)}", s)
        return json.loads(out) if out and out.strip() else {}

    def create_bucket(self, bucket: str, location: str) -> dict:
        return self.call("POST", f"{API}/b?project={q(self.project)}", {
            "name": bucket, "location": location, "storageClass": "STANDARD",
            "iamConfiguration": {"uniformBucketLevelAccess": {"enabled": True}, "publicAccessPrevention": "enforced"},
            "softDeletePolicy": {"retentionDurationSeconds": "0"},
            "labels": {"app": "cloud-microfeatures", "day": "68"}})

    def upload(self, bucket: str, name: str, data: bytes) -> dict:
        return self.call("POST", f"{UPLOAD}/b/{bucket}/o?uploadType=media&name={q(name)}", data,
                         ctype=content_type(name))

    def set_lifecycle(self, bucket: str, rules: list[dict]) -> dict:
        return self.call("PATCH", f"{API}/b/{bucket}?fields=lifecycle", {"lifecycle": {"rule": rules}})

    def lifecycle(self, bucket: str) -> list[dict]:
        return (self.call("GET", f"{API}/b/{bucket}?fields=lifecycle").get("lifecycle") or {}).get("rule") or []

    def objects(self, bucket: str) -> list[dict]:
        items, token = [], ""
        while True:
            r = self.call("GET", f"{API}/b/{bucket}/o?maxResults=1000" + (f"&pageToken={token}" if token else ""))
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
    try:
        for it in g.objects(bucket):
            g.delete_object(bucket, it["name"])
        g.delete_bucket(bucket)
        return True
    except GcsError as e:
        if e.status == 404:
            return True
        print(f"::warning title={TITLE} cleanup::{redact(str(e), bucket)}")
        return False


def redact(text: str, bucket: str = "") -> str:
    project = os.environ.get("GCP_PROJECT_ID", "")
    if project:
        text = text.replace(project, "<project>")
    if bucket:
        text = text.replace(bucket, "<bucket>")
    text = re.sub(r"cmf-d68-[a-z0-9-]+", "<bucket>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<account>", text)
    return re.sub(r"\b\d{6,}\b", "<number>", text)


def normalise(rules: list[dict]) -> list[dict]:
    """The service may return integers as JSON numbers or strings, and list fields in its own order."""
    out = []
    for r in rules:
        c = {k: (int(v) if k in ("age", "sizeAboveBytes", "sizeBelowBytes") else sorted(v) if isinstance(v, list)
                 else v) for k, v in (r.get("condition") or {}).items()}
        out.append({"action": dict(r.get("action") or {}), "condition": c})
    return out


def same_rules(stored: list[dict], sent: list[dict]) -> bool:
    """Every rule comes back with the action and every condition sent (a field the service adds is tolerated)."""
    a, b = normalise(stored), normalise(sent)
    return len(a) == len(b) and all(
        x["action"] == y["action"] and all(x["condition"].get(k) == v for k, v in y["condition"].items())
        for x, y in zip(a, b))


def probe(g: Gcs, bucket: str, rules: list[dict]) -> tuple[bool, str]:
    """True if the service refused this lifecycle configuration with HTTP 400."""
    try:
        g.set_lifecycle(bucket, rules)
        return False, "accepted"
    except GcsError as e:
        if e.status == 400:
            return True, str(e).split(": ", 1)[-1]
        raise


BAD_ABORT = [{"action": {"type": "AbortIncompleteMultipartUpload"},
              "condition": {"age": 7, "sizeAboveBytes": 1024}}]
BAD_TOO_BIG = [{"action": {"type": "Delete"}, "condition": {"age": 1, "sizeAboveBytes": TIB5 + 1}}]


def run_cloud(g: Gcs, location: str, bucket: str | None = None) -> int:
    f = files()
    s = summarise()
    for old in g.buckets(PREFIX):                     # an interrupted earlier run
        teardown(g, old)
    bucket = bucket or PREFIX + uuid.uuid4().hex[:12]
    try:
        g.create_bucket(bucket, location)
        for name, data in f.items():
            g.upload(bucket, name, data)
        g.set_lifecycle(bucket, RULES)
        stored = g.lifecycle(bucket)
        if not same_rules(stored, RULES):
            print(f"::error title={TITLE} lifecycle not stored as sent::sent {json.dumps(normalise(RULES))[:350]} "
                  f"got {redact(json.dumps(normalise(stored)), bucket)[:350]}")
            return 1
        objs = g.objects(bucket)
        got = {o["name"]: (int(o.get("size", 0)), o.get("md5Hash", ""), o.get("storageClass", "")) for o in objs}
        want = {n: (len(b), base64.b64encode(hashlib.md5(b).digest()).decode(), "STANDARD") for n, b in f.items()}
        if got != want:
            diff = sorted(n for n in set(got) | set(want) if got.get(n) != want.get(n))
            print(f"::error title={TITLE} objects differ from local::{len(diff)} objects, e.g. "
                  f"{redact(str([(n, got.get(n), want.get(n)) for n in diff[:2]]), bucket)[:600]}")
            return 1
        cloud_sel = select({n: v[0] for n, v in got.items()}, normalise(stored))
        local_sel = select({n: len(b) for n, b in f.items()})
        if cloud_sel != local_sel:
            print(f"::error title={TITLE} rule selection differs::cloud {[len(x) for x in cloud_sel]} vs local "
                  f"{[len(x) for x in local_sel]}")
            return 1
        abort_refused, abort_msg = probe(g, bucket, BAD_ABORT)
        big_refused, big_msg = probe(g, bucket, BAD_TOO_BIG)
        for ok, what, msg in ((abort_refused, "sizeAboveBytes on AbortIncompleteMultipartUpload", abort_msg),
                              (big_refused, "sizeAboveBytes above 5 TiB", big_msg)):
            if not ok:
                print(f"::warning title={TITLE}::{what} was accepted, against the documented limit")
        r = s["rules"]
        print(f"::notice title={TITLE}::lifecycle with sizeAboveBytes / sizeBelowBytes accepted and stored "
              f"unchanged on a {s['objects']}-object landing bucket. Rules select {r[0]['matched']} broken scan "
              f"exports (<64 B; age-only would delete all {r[0]['age_only_would_match']}), {r[1]['matched']} "
              f"snapshots >128 KiB for Nearline (of {r[1]['age_only_would_match']}), {r[2]['matched']} web-size "
              f"photos 16-256 KiB for Coldline (of {r[2]['age_only_would_match']}), from the service's own sizes, "
              f"equal to local; the 4 objects exactly on a threshold are left alone. Size condition on "
              f"AbortIncompleteMultipartUpload refused: {abort_refused}; above 5 TiB refused: {big_refused}")
        if abort_refused or big_refused:
            print(f"::notice title={TITLE} refusals::{redact('abort: ' + abort_msg + ' | 5 TiB: ' + big_msg, bucket)[:700]}")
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
        {"engine": "Python plan (local) / Cloud Storage JSON API bucket lifecycle with size conditions (cloud)",
         **summary}, indent=2) + "\n")
    (HERE / "lifecycle.json").write_text(json.dumps({"rule": RULES}, indent=2) + "\n")
    print(json.dumps(summary, indent=1))
