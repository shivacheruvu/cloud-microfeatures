"""Day 70 (Google Cloud): a "grocery supplier feeds" data product in Knowledge Catalog whose assets are custom catalog
entries (feeds that live outside BigQuery), not BigQuery tables.

  python data_product.py --local   # build and check the plan against the documented rules; writes result.json
  python data_product.py --cloud   # create the entry type, custom entry group, entries, data product and data assets
                                   # through the Dataplex REST API, require the listed assets to equal the plan, and
                                   # delete everything (also leftovers from an interrupted earlier run)

New feature (Knowledge Catalog release notes, 2026-12-10): data products can use entries in custom entry groups as data
assets. Documented rules the planner enforces: data product IDs match ^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$; assets are in
the data product's region; at most 10 assets per add and 50 per data product; only catalog entries in *custom* entry
groups are accepted (system groups such as @bigquery are not).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Google Cloud day 70"
API = "https://dataplex.googleapis.com/v1"
ENTRY_TYPE = "cmf-d70-grocery-feed"
ENTRY_GROUP = "cmf-d70-grocery-feeds"
PRODUCT = "cmf-d70-grocery-supplier-feeds"
GROUP_ENTRY = f"{ENTRY_GROUP}_entry"  # the entry group's own entry, made by the service
ID_RE = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")
MAX_PER_ADD, MAX_PER_PRODUCT = 10, 50

# The feeds the grocery pipelines read that are not BigQuery tables: each becomes a custom entry.
FEEDS = [
    {"id": "anteater-scan-export", "name": "ANTeater scan export", "system": "ANTeater",
     "desc": "Daily CSV of barcode scans per store (landing bucket, one file per store per day)"},
    {"id": "off-daily-delta", "name": "Open Food Facts daily delta", "system": "Open Food Facts",
     "desc": "Products changed in the last 24 h (JSONL delta export, ODbL)"},
    {"id": "supplier-price-book", "name": "Supplier price book", "system": "Supplier EDI",
     "desc": "Weekly cost price per supplier SKU (EDI 832 converted to Parquet)"},
    {"id": "store-planogram", "name": "Store planogram", "system": "Space planning",
     "desc": "Aisle and shelf position per product per store (monthly JSON export)"},
]
# Candidates that the rules turn away (local only): a BigQuery-system entry and an entry in another region.
REJECTED_CANDIDATES = [
    {"resource_group": "@bigquery", "location": "us-central1", "id": "pos-daily-sales",
     "why": "system entry group: only entries in custom entry groups can be data assets"},
    {"resource_group": ENTRY_GROUP, "location": "europe-west1", "id": "eu-loyalty-feed",
     "why": "different region from the data product"},
]


def entry_name(project: str, location: str, entry: str, group: str = ENTRY_GROUP) -> str:
    return f"projects/{project}/locations/{location}/entryGroups/{group}/entries/{entry}"


def asset_resource(project: str, location: str, entry: str) -> str:
    """IAM full resource name of a catalog entry (the format data assets take)."""
    return "//dataplex.googleapis.com/" + entry_name(project, location, entry)


def asset_id(entry: str) -> str:
    return entry  # entry IDs already follow the data product ID pattern


def check_candidate(c: dict, location: str) -> str | None:
    """Why a candidate entry can't be an asset of this data product, or None."""
    if c["resource_group"].startswith("@"):
        return "system entry group"
    if c["location"] != location:
        return "different region"
    if not ID_RE.match(c["id"]):
        return "invalid id"
    return None


def plan(project: str = "PROJECT", location: str = "us-central1") -> dict:
    assert ID_RE.match(PRODUCT) and ID_RE.match(ENTRY_GROUP) and ID_RE.match(ENTRY_TYPE)
    candidates = [{"resource_group": ENTRY_GROUP, "location": location, "id": f["id"]} for f in FEEDS]
    candidates += REJECTED_CANDIDATES
    accepted, rejected = [], []
    for c in candidates:
        why = check_candidate(c, location)
        (rejected if why else accepted).append({"id": c["id"], **({"why": why} if why else {})})
    assert len(accepted) <= MAX_PER_PRODUCT
    batches = [accepted[i:i + MAX_PER_ADD] for i in range(0, len(accepted), MAX_PER_ADD)]
    return {
        "location": location,
        "entry_type": ENTRY_TYPE,
        "entry_group": ENTRY_GROUP,
        "entries": [f["id"] for f in FEEDS],
        "data_product": PRODUCT,
        "assets": sorted(asset_resource(project, location, a["id"]) for a in accepted),
        "rejected": rejected,
        "add_batches": len(batches),
    }


def summarise(p: dict) -> dict:
    return {
        "engine": "Local planner over the documented data product rules / Dataplex REST API (cloud)",
        "location": p["location"],
        "data_product": p["data_product"],
        "custom_entry_group": p["entry_group"],
        "entries": len(p["entries"]),
        "assets": len(p["assets"]),
        "asset_ids": [a.rsplit("/", 1)[1] for a in p["assets"]],
        "rejected": p["rejected"],
        "add_batches": p["add_batches"],
        "limits": {"assets_per_add": MAX_PER_ADD, "assets_per_product": MAX_PER_PRODUCT},
        "bigquery_assets": 0,
    }


# ---------------------------------------------------------------- cloud (Dataplex REST)
def _token() -> str:
    return subprocess.run(["gcloud", "auth", "print-access-token"], check=True, capture_output=True,
                          text=True).stdout.strip()


def http(method: str, url: str, body: bytes | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


def error_text(out: bytes) -> str:
    try:
        return json.loads(out)["error"]["message"][:300]
    except Exception:  # noqa: BLE001
        return out[:300].decode(errors="replace")


class Dataplex:
    """The Dataplex calls this day needs. `transport` is swapped for a fake in the local test."""

    def __init__(self, project: str, location: str, transport=None, sleep=time.sleep):
        self.project, self.location = project, location
        self.t, self.sleep = transport or http, sleep
        self.retries = 0
        self.base = f"{API}/projects/{project}/locations/{location}"

    def call(self, method, url, body=None, ok=(200,)):
        for attempt in range(6):  # Dataplex has a per-minute, per-user, per-region request quota: back off on 429
            s, out = self.t(method, url, json.dumps(body).encode() if body is not None else None)
            if s != 429:
                break
            self.retries += 1
            self.sleep(15 * (attempt + 1))
        if s not in ok:
            raise ApiError(s, error_text(out))
        return json.loads(out) if out.strip() else {}

    def wait(self, op: dict) -> dict:
        """Poll a long-running operation until done; raise on an operation error."""
        for i in range(60):
            if op.get("done"):
                if "error" in op:
                    raise ApiError(op["error"].get("code", 0), op["error"].get("message", "")[:300])
                return op.get("response", {})
            if not op.get("name"):
                return op
            self.sleep(min(3 + 2 * i, 15))
            op = self.call("GET", f"{API}/{op['name']}")
        raise ApiError(0, "operation did not finish in time")

    def gone(self, method, url):
        """Delete; 404 is fine. Long-running deletes are waited for."""
        try:
            out = self.call(method, url, ok=(200, 204))
            if out.get("name", "").count("/operations/"):
                self.wait(out)
        except ApiError as e:
            if e.status != 404:
                raise

    # resources
    def create_entry_type(self):
        self.wait(self.call("POST", f"{self.base}/entryTypes?entryTypeId={ENTRY_TYPE}",
                            {"displayName": "Grocery feed", "description": "A grocery data feed outside BigQuery "
                                                                           "(cloud-microfeatures day 70)"}))

    def create_entry_group(self):
        self.wait(self.call("POST", f"{self.base}/entryGroups?entryGroupId={ENTRY_GROUP}",
                            {"displayName": "Grocery feeds", "description": "Custom entry group for grocery feeds "
                                                                            "(cloud-microfeatures day 70)"}))

    def create_entry(self, feed: dict):
        self.call("POST", f"{self.base}/entryGroups/{ENTRY_GROUP}/entries?entryId={feed['id']}",
                  {"entryType": f"projects/{self.project}/locations/{self.location}/entryTypes/{ENTRY_TYPE}",
                   "entrySource": {"displayName": feed["name"], "description": feed["desc"],
                                   "system": feed["system"]}})

    def create_product(self, owner: str):
        self.wait(self.call("POST", f"{self.base}/dataProducts?data_product_id={PRODUCT}",
                            {"displayName": "Grocery supplier feeds",
                             "description": "Feeds the grocery pipelines read that are not BigQuery tables: scans, "
                                            "Open Food Facts deltas, supplier price books, planograms.",
                             "ownerEmails": [owner]}))

    def create_asset(self, aid: str, resource: str):
        self.wait(self.call("POST", f"{self.base}/dataProducts/{PRODUCT}/dataAssets?data_asset_id={aid}",
                            {"resource": resource}))

    def list_assets(self) -> list[dict]:
        out, token = [], ""
        for _ in range(10):
            page = self.call("GET", f"{self.base}/dataProducts/{PRODUCT}/dataAssets?pageSize=50"
                                    + (f"&pageToken={urllib.parse.quote(token)}" if token else ""))
            out += page.get("dataAssets", [])
            token = page.get("nextPageToken", "")
            if not token:
                break
        return out

    def list_entries(self) -> tuple[list[str], bool]:
        """The feed entries, and whether the entry group's own catalog entry (<group>_entry, created by the service
        with the group, first seen on the 2026-12-14 UTC run) was listed alongside them."""
        page = self.call("GET", f"{self.base}/entryGroups/{ENTRY_GROUP}/entries?pageSize=50")
        ids = sorted(e["name"].rsplit("/", 1)[1] for e in page.get("entries", []))
        return [i for i in ids if i != GROUP_ENTRY], GROUP_ENTRY in ids

    def cleanup(self):
        try:
            assets = self.list_assets()
        except ApiError as e:
            if e.status != 404:
                raise
            assets = []
        names = {a["name"] for a in assets}  # listed, plus every planned ID in case the list missed one
        names |= {f"projects/{self.project}/locations/{self.location}/dataProducts/{PRODUCT}/dataAssets/"
                  f"{asset_id(f['id'])}" for f in FEEDS}
        for n in sorted(names):
            self.gone("DELETE", f"{API}/{n}")
        self.gone("DELETE", f"{self.base}/dataProducts/{PRODUCT}")
        for f in FEEDS:
            self.gone("DELETE", f"{self.base}/entryGroups/{ENTRY_GROUP}/entries/{f['id']}")
        self.gone("DELETE", f"{self.base}/entryGroups/{ENTRY_GROUP}")
        self.gone("DELETE", f"{self.base}/entryTypes/{ENTRY_TYPE}")


def normalise(resource: str, project: str, number: str | None) -> str:
    return resource.replace(f"/projects/{number}/", f"/projects/{project}/") if number else resource


def run_cloud(dp: Dataplex, owner: str, number: str | None = None) -> int:
    p = plan(dp.project, dp.location)
    redact = lambda s: s.replace(dp.project, "<project>").replace(number or "\0", "<number>")  # noqa: E731
    try:
        dp.cleanup()
        dp.create_entry_type()
        dp.create_entry_group()
        for f in FEEDS:
            dp.create_entry(f)
        dp.create_product(owner)
        accepted = [r.rsplit("/", 1)[1] for r in p["assets"]]
        forms = {"project id": lambda e: asset_resource(dp.project, dp.location, e)}
        if number:
            forms["project number"] = lambda e: asset_resource(number, dp.location, e)
        form_used, first_error = None, None
        for label, form in forms.items():  # the documented IAM full resource name; projects/ may need the number
            try:
                dp.create_asset(asset_id(accepted[0]), form(accepted[0]))
                form_used = label
                break
            except ApiError as e:
                first_error = first_error or e
                if e.status != 400:
                    raise
        if form_used is None:
            raise first_error
        for e in accepted[1:]:
            dp.create_asset(asset_id(e), forms[form_used](e))

        listed = sorted(normalise(a.get("resource", ""), dp.project, number) for a in dp.list_assets())
        entries, group_entry = dp.list_entries()
        errors = []
        if listed != p["assets"]:
            errors.append(f"assets {[a.rsplit('/', 1)[-1] for a in listed]} != plan "
                          f"{[a.rsplit('/', 1)[-1] for a in p['assets']]}")
        if entries != sorted(p["entries"]):
            errors.append(f"entries {entries} != plan {sorted(p['entries'])}")
        if errors:
            print(f"::error title={TITLE} differs from the plan::{redact('; '.join(errors))[:900]}")
            return 1
        print(f"::notice title={TITLE}: data product from custom catalog entries::{len(listed)} custom entries "
              f"({', '.join(entries)}) from custom entry group {ENTRY_GROUP} are the data assets of data product "
              f"{PRODUCT} in {dp.location} ({form_used} form, 0 BigQuery assets) = plan"
              + ("; the group's own entry is listed too and is not an asset" if group_entry else "")
              + (f"; {dp.retries} quota retries" if dp.retries else ""))
        return 0
    except ApiError as e:
        print(f"::error title={TITLE} failed::{redact(str(e))[:700]}")
        return 1
    finally:
        try:
            dp.cleanup()
            print(f"::notice title={TITLE} cleanup::assets, data product, entries, entry group and entry type deleted")
        except ApiError as e:
            print(f"::warning title={TITLE} cleanup::{redact(str(e))[:500]}")


def main(argv) -> int:
    if "--cloud" in argv:
        project = os.environ["GCP_PROJECT_ID"]
        owner = subprocess.run(["gcloud", "config", "get-value", "account"], capture_output=True,
                               text=True).stdout.strip()
        number = os.environ.get("GCP_PROJECT_NUMBER") or None
        return run_cloud(Dataplex(project, os.environ.get("GCP_REGION", "us-central1")), owner, number)
    result = summarise(plan())
    (HERE / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in ("entries", "assets", "add_batches")}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
