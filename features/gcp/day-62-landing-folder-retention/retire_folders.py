"""Day 62 (Google Cloud): retention for the POS landing zone with Cloud Storage's new **recursive folder delete**
(`folders.deleteRecursive`, Google Cloud release notes, 2026-11-20): in a bucket with hierarchical namespace, one call
deletes a non-empty folder with every subfolder and object in it, as a long-running operation.

  python retire_folders.py            # local: build the landing tree and the retention plan, write result.json
  python retire_folders.py --cloud    # GitHub Actions: run it on a short-lived hierarchical-namespace bucket

The story: each store drops its daily POS export into `pos/date=YYYY-MM-DD/store=<id>/part-000.csv`, and the loader
writes `pos/date=YYYY-MM-DD/_SUCCESS` when a day is complete. The landing zone keeps 4 days. On 2026-12-04 three days
are past retention. Before, retiring a day meant deleting every object and then every (now empty) folder, deepest
first: 8 calls per day here. With `deleteRecursive` it is one call per day, and the service walks the tree.

The cloud run creates the bucket (hierarchical namespace, uniform access, soft delete off so nothing lingers),
uploads the 29 objects, checks the folder tree the service built equals the plan, retires the three expired days with
one `deleteRecursive` each (polling each operation until done), then requires the remaining objects (name, size, MD5)
and folders to equal the local plan exactly. The bucket itself is removed with one more `deleteRecursive` on `pos/`
and a bucket delete; leftovers from an interrupted earlier run are removed first.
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
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
AS_OF = date(2026, 12, 4)
DAYS = [AS_OF - timedelta(days=i) for i in range(6, -1, -1)]          # 2026-11-28 .. 2026-12-04
STORES = ["chi01", "chi02", "chi03"]
KEEP_DAYS = 4
SKUS = [("0001", "bananas 1 lb", 0.69), ("0002", "whole milk 1 gal", 3.89), ("0003", "sourdough loaf", 4.99),
        ("0004", "eggs dozen", 3.29), ("0005", "baby spinach 5 oz", 3.49), ("0006", "cheddar 8 oz", 4.29)]
PREFIX = "cmf-d62-"
API = "https://storage.googleapis.com/storage/v1"
UPLOAD = "https://storage.googleapis.com/upload/storage/v1"
TITLE = "Google Cloud day 62"


# ---- the landing tree and the plan (local, deterministic) ------------------------------------------------------

def export_csv(day_idx: int, store_idx: int) -> bytes:
    rows = ["sku,description,qty,unit_price"]
    n = 3 + (day_idx + store_idx) % 3
    for k in range(n):
        sku, desc, price = SKUS[(day_idx * 2 + store_idx + k) % len(SKUS)]
        rows.append(f"{sku},{desc},{1 + (day_idx + 3 * store_idx + k) % 4},{price:.2f}")
    return ("\n".join(rows) + "\n").encode()


def files() -> dict[str, bytes]:
    out: dict[str, bytes] = {
        "pos/_retention.json": json.dumps({"keep_days": KEEP_DAYS, "layout": "pos/date=YYYY-MM-DD/store=<id>/"},
                                          sort_keys=True).encode()}
    for di, d in enumerate(DAYS):
        for si, s in enumerate(STORES):
            out[f"pos/date={d.isoformat()}/store={s}/part-000.csv"] = export_csv(di, si)
        out[f"pos/date={d.isoformat()}/_SUCCESS"] = b""
    return out


def folders_of(names) -> list[str]:
    """Every folder a hierarchical-namespace bucket creates for these object names (each parent prefix)."""
    out = set()
    for n in names:
        parts = n.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            out.add("/".join(parts[:i]) + "/")
    return sorted(out)


def expired_days() -> list[str]:
    cutoff = AS_OF - timedelta(days=KEEP_DAYS - 1)                      # keep 2026-12-01 .. 2026-12-04
    return [f"pos/date={d.isoformat()}/" for d in DAYS if d < cutoff]


def md5_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data).digest()).decode()


def csv_rows(data: bytes) -> int:
    return max(0, len(data.decode().strip().splitlines()) - 1) if data else 0


def plan() -> dict:
    f = files()
    retire = expired_days()
    gone = {n: b for n, b in f.items() if any(n.startswith(r) for r in retire)}
    kept = {n: b for n, b in f.items() if n not in gone}
    folders_before = folders_of(f)
    folders_after = folders_of(kept)
    folders_gone = [x for x in folders_before if x not in folders_after]
    return {
        "files": f, "retire": retire, "kept": kept, "gone": gone,
        "folders_before": folders_before, "folders_after": folders_after, "folders_gone": folders_gone,
    }


def summarise(p: dict | None = None) -> dict:
    p = p or plan()
    per_day = []
    for r in p["retire"]:
        objs = [n for n in p["gone"] if n.startswith(r)]
        fold = [x for x in p["folders_gone"] if x.startswith(r)]
        per_day.append({"folder": r, "objects": len(objs), "subfolders": len(fold) - 1,
                        "pos_rows": sum(csv_rows(p["gone"][n]) for n in objs),
                        "old_way_calls": len(objs) + len(fold), "recursive_calls": 1})
    return {
        "as_of": AS_OF.isoformat(), "keep_days": KEEP_DAYS, "stores": len(STORES), "days_landed": len(DAYS),
        "objects_uploaded": len(p["files"]), "folders_created": len(p["folders_before"]),
        "days_retired": len(p["retire"]), "retired": per_day,
        "objects_deleted": len(p["gone"]), "folders_deleted": len(p["folders_gone"]),
        "bytes_deleted": sum(len(b) for b in p["gone"].values()),
        "pos_rows_deleted": sum(csv_rows(b) for b in p["gone"].values()),
        "recursive_calls": len(p["retire"]),
        "old_way_calls": sum(d["old_way_calls"] for d in per_day),
        "objects_after": len(p["kept"]), "folders_after": len(p["folders_after"]),
        "pos_rows_kept": sum(csv_rows(b) for b in p["kept"].values()),
        "days_kept": sorted({n.split("/")[1] for n in p["kept"] if n.count("/") >= 2}),
    }


# ---- cloud (Cloud Storage JSON API with the runner's gcloud token) --------------------------------------------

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

    def __init__(self, project: str, transport=None, sleep=time.sleep):
        self.project, self.t, self.sleep = project, transport or http, sleep

    def call(self, method, url, body=None, ok=(200,), ctype="application/json"):
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        s, out = self.t(method, url, data, ctype)
        if s not in ok:
            where = url.split("?")[0].split("/storage/v1/")[-1]
            raise GcsError(f"{method} {where} -> HTTP {s}: {error_text(out)}", s)
        return json.loads(out) if out and out.strip() else {}

    def create_bucket(self, bucket: str, location: str) -> dict:
        return self.call("POST", f"{API}/b?project={q(self.project)}", {
            "name": bucket, "location": location,
            "hierarchicalNamespace": {"enabled": True},
            "iamConfiguration": {"uniformBucketLevelAccess": {"enabled": True}, "publicAccessPrevention": "enforced"},
            "softDeletePolicy": {"retentionDurationSeconds": "0"},
            "labels": {"app": "cloud-microfeatures", "day": "62"}})

    def upload(self, bucket: str, name: str, data: bytes) -> dict:
        return self.call("POST", f"{UPLOAD}/b/{bucket}/o?uploadType=media&name={q(name)}", data, ctype="text/csv")

    def objects(self, bucket: str) -> list[dict]:
        items, token = [], ""
        while True:
            r = self.call("GET", f"{API}/b/{bucket}/o?maxResults=1000" + (f"&pageToken={token}" if token else ""))
            items += r.get("items") or []
            token = r.get("nextPageToken")
            if not token:
                return items

    def folders(self, bucket: str) -> list[str]:
        items, token = [], ""
        while True:
            r = self.call("GET", f"{API}/b/{bucket}/folders?pageSize=1000" + (f"&pageToken={token}" if token else ""))
            items += [f["name"] for f in r.get("items") or []]
            token = r.get("nextPageToken")
            if not token:
                return sorted(items)

    def delete_recursive(self, bucket: str, folder: str, timeout_s: int = 300) -> dict:
        """POST b/{bucket}/folders/{folder}/deleteRecursive -> a long-running operation; poll it until done."""
        op = self.call("POST", f"{API}/b/{bucket}/folders/{q(folder)}/deleteRecursive")
        waited = 0.0
        while not op.get("done"):
            if waited > timeout_s:
                raise GcsError(f"deleteRecursive on {folder} not done after {timeout_s}s")
            self.sleep(2)
            waited += 2
            op_id = op["name"].rsplit("/", 1)[-1]
            op = self.call("GET", f"{API}/b/{bucket}/operations/{q(op_id)}")
        if op.get("error"):
            raise GcsError(f"deleteRecursive on {folder} failed: {op['error'].get('message', op['error'])}")
        return op

    def delete_object(self, bucket: str, name: str) -> None:
        self.call("DELETE", f"{API}/b/{bucket}/o/{q(name)}", ok=(200, 204, 404))

    def delete_bucket(self, bucket: str) -> None:
        self.call("DELETE", f"{API}/b/{bucket}", ok=(200, 204, 404))

    def buckets(self, prefix: str) -> list[str]:
        r = self.call("GET", f"{API}/b?project={q(self.project)}&prefix={prefix}&maxResults=100")
        return [b["name"] for b in r.get("items") or []]


def teardown(g: Gcs, bucket: str) -> bool:
    """Every top-level folder goes with one deleteRecursive, loose objects one by one, then the bucket. Never raises."""
    try:
        for f in g.folders(bucket):
            if f.count("/") == 1:
                g.delete_recursive(bucket, f)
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
    text = re.sub(r"cmf-d62-[a-z0-9-]+", "<bucket>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<account>", text)
    return re.sub(r"\b\d{6,}\b", "<number>", text)


def compare(p: dict, objects: list[dict], folders: list[str]) -> list[str]:
    errors = []
    got = {o["name"]: (int(o.get("size", 0)), o.get("md5Hash", "")) for o in objects}
    want = {n: (len(b), md5_b64(b)) for n, b in p["kept"].items()}
    missing = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    if missing:
        errors.append(f"{len(missing)} kept objects missing, e.g. {missing[:2]}")
    if extra:
        errors.append(f"{len(extra)} objects should be gone, e.g. {extra[:2]}")
    changed = sorted(n for n in set(want) & set(got) if want[n] != got[n])
    if changed:
        errors.append(f"{len(changed)} kept objects changed, e.g. {changed[:2]}")
    if folders != p["folders_after"]:
        errors.append(f"folders {len(folders)} != plan {len(p['folders_after'])}: extra "
                      f"{sorted(set(folders) - set(p['folders_after']))[:2]}, missing "
                      f"{sorted(set(p['folders_after']) - set(folders))[:2]}")
    return errors


def run_cloud(g: Gcs, location: str, bucket: str | None = None) -> int:
    p = plan()
    s = summarise(p)
    for old in g.buckets(PREFIX):                     # an interrupted earlier run
        teardown(g, old)
    bucket = bucket or PREFIX + uuid.uuid4().hex[:12]
    try:
        g.create_bucket(bucket, location)
        for name, data in p["files"].items():
            g.upload(bucket, name, data)
        before = g.folders(bucket)
        if before != p["folders_before"]:
            print(f"::error title={TITLE}::the service built {len(before)} folders, the plan expects "
                  f"{len(p['folders_before'])}: {redact(str(sorted(set(before) ^ set(p['folders_before']))[:4]))}")
            return 1
        t0 = time.time()
        for folder in p["retire"]:
            g.delete_recursive(bucket, folder)
        secs = time.time() - t0
        errors = compare(p, g.objects(bucket), g.folders(bucket))
        if errors:
            print(f"::error title={TITLE} differs from the plan::{redact('; '.join(errors), bucket)[:900]}")
            return 1
        print(f"::notice title={TITLE}::{s['objects_uploaded']} POS landing objects in {s['folders_created']} "
              f"folders; {s['days_retired']} expired days retired with {s['recursive_calls']} deleteRecursive calls "
              f"(object-by-object would take {s['old_way_calls']}) in {secs:.0f}s: {s['objects_deleted']} objects, "
              f"{s['folders_deleted']} folders, {s['pos_rows_deleted']} POS rows gone; {s['objects_after']} objects "
              f"and {s['folders_after']} folders left, equal to the local plan (names, sizes, MD5)")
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
        {"engine": "Python plan (local) / Cloud Storage JSON API folders.deleteRecursive (cloud)", **summary},
        indent=2) + "\n")
    print(json.dumps(summary, indent=1))
