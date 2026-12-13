"""Day 68 (Databricks): one Unity Catalog schema holds the supplier credentials of 30 stores (150 secrets), past the
old limit of 100 secrets per schema.

  python secrets_vault.py --local        # the scenario against an in-memory store that follows the documented
                                         # Unity Catalog secrets rules and limits; writes result.json
  python secrets_vault.py --databricks   # the same scenario against the Unity Catalog secrets REST API in a scratch
                                         # schema; every step's outcome must equal the local run

Scenario: create 150 secrets (30 stores x 5 suppliers) in one schema; list them in pages of 100 (names and
comments only, no values); read one value back; rotate the 30 produce-distributor secrets and read one back; a 151st
create with a duplicate name is refused; delete everything. No SQL warehouse or cluster is needed: everything is
Unity Catalog REST. Values are random per run, compared by SHA-256 and never printed or written.

Databricks access comes from DATABRICKS_HOST / DATABRICKS_TOKEN (GitHub Actions secrets). The hostname, workspace
ID and region are never printed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets as pysecrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "microfeatures_day68"
STORES = [f"s{n:02d}" for n in range(1, 31)]
SUPPLIERS = {
    "dairy_coop": "SFTP password for the dairy co-op order drop",
    "produce_dist": "API key for the produce distributor's EDI gateway",
    "bakery": "Basic-auth password for the bakery's standing-order portal",
    "off_api": "Open Food Facts write-API token used for product corrections",
    "pos_vendor": "POS vendor support-portal token",
}
ROTATE = "produce_dist"
OLD_SCHEMA_LIMIT, SCHEMA_LIMIT, METASTORE_LIMIT = 100, 1000, 10000
PAGE = 100
SCHEME = "https"  # tests point the client at a local transport


def names() -> list[str]:
    return [f"{store}_{sup}" for store in STORES for sup in SUPPLIERS]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class ApiError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(f"{status} {code}")
        self.status, self.code = status, code


# ---------------------------------------------------------------- local model of the documented behaviour
class LocalSecrets:
    """In-memory Unity Catalog secrets: unique names per schema, <= 1,000 per schema, values only with
    include_value, list paged by page_size, PATCH with update_mask, DELETE."""

    def __init__(self, schema_limit: int = SCHEMA_LIMIT):
        self.items: dict[str, dict] = {}
        self.limit = schema_limit

    def create(self, catalog, schema, name, value, comment):
        if name in self.items:
            raise ApiError(409, "RESOURCE_ALREADY_EXISTS")
        if len(self.items) >= self.limit:
            raise ApiError(400, "QUOTA_EXCEEDED")
        self.items[name] = {"name": name, "full_name": f"{catalog}.{schema}.{name}", "comment": comment,
                            "value": value}

    def list(self, catalog, schema, page_token=None):
        keys = sorted(self.items)
        start = int(page_token or 0)
        page = [{k: v for k, v in self.items[n].items() if k != "value"} for n in keys[start:start + PAGE]]
        nxt = str(start + PAGE) if start + PAGE < len(keys) else None
        return page, nxt

    def get(self, full_name, include_value=False):
        name = full_name.split(".")[-1]
        if name not in self.items:
            raise ApiError(404, "RESOURCE_DOES_NOT_EXIST")
        item = {k: v for k, v in self.items[name].items() if k != "value"}
        if include_value:
            item["effective_value"] = self.items[name]["value"]
        return item

    def update(self, full_name, value):
        name = full_name.split(".")[-1]
        if name not in self.items:
            raise ApiError(404, "RESOURCE_DOES_NOT_EXIST")
        self.items[name]["value"] = value

    def delete(self, full_name):
        if self.items.pop(full_name.split(".")[-1], None) is None:
            raise ApiError(404, "RESOURCE_DOES_NOT_EXIST")


# ---------------------------------------------------------------- the scenario (same code for local and cloud)
def scenario(store, catalog: str, rng=pysecrets.token_urlsafe) -> dict:
    steps = []

    def step(name, outcome, **extra):
        steps.append({"step": name, "outcome": outcome, **extra})

    values = {}
    created, refused = 0, []
    for n in names():
        values[n] = rng(24)
        sup = n.split("_", 1)[1]
        try:
            store.create(catalog, SCHEMA, n, values[n], f"{SUPPLIERS[sup]} (store {n[:3]})")
            created += 1
        except ApiError as e:
            refused.append((n, e.code))
    step("create 150 secrets in one schema", "ok" if created == len(names()) else "refused",
         created=created, refused=len(refused), past_old_limit=max(0, created - OLD_SCHEMA_LIMIT))

    listed, pages, token, has_value = [], 0, None, False
    while True:
        page, token = store.list(catalog, SCHEMA, token)
        pages += 1
        listed += [p.get("name") or p.get("full_name", "").split(".")[-1] for p in page]
        has_value = has_value or any("effective_value" in p or "value" in p for p in page)
        if not token or pages > 20:
            break
    step("list in pages of 100", "ok" if sorted(listed) == sorted(names()) and not has_value else "mismatch",
         listed=len(listed), pages=pages, values_in_list=has_value)

    probe = f"{STORES[6]}_dairy_coop"
    got = store.get(f"{catalog}.{SCHEMA}.{probe}", include_value=True)
    meta = store.get(f"{catalog}.{SCHEMA}.{probe}")
    step("read one value", "ok" if _matches(got, values[probe]) and "effective_value" not in meta
         else "mismatch", value_without_include_value="effective_value" in meta)

    rotated = 0
    for s in STORES:
        n = f"{s}_{ROTATE}"
        values[n] = rng(24)
        store.update(f"{catalog}.{SCHEMA}.{n}", values[n])
        rotated += 1
    probe2 = f"{STORES[-1]}_{ROTATE}"
    got = store.get(f"{catalog}.{SCHEMA}.{probe2}", include_value=True)
    step("rotate the produce-distributor secrets", "ok" if _matches(got, values[probe2]) else "mismatch",
         rotated=rotated)

    try:
        store.create(catalog, SCHEMA, names()[0], rng(24), "duplicate")
        step("duplicate name refused", "accepted")
    except ApiError as e:
        step("duplicate name refused", "ok" if e.status in (400, 409) else f"error {e.status}")

    deleted = 0
    for n in names():
        try:
            store.delete(f"{catalog}.{SCHEMA}.{n}")
            deleted += 1
        except ApiError:
            pass
    left, _ = store.list(catalog, SCHEMA, None)
    step("delete all", "ok" if deleted == len(names()) and not left else "mismatch", deleted=deleted, left=len(left))
    return {"steps": steps}


def _value(item: dict) -> str | None:
    """SHA-256 of the returned value; if the API hands the value back base64-encoded, of the decoded text."""
    v = item.get("effective_value", item.get("value"))
    return None if v is None else digest(v)


def _matches(item: dict, value: str) -> bool:
    v = item.get("effective_value", item.get("value"))
    if v is None:
        return False
    if v == value:
        return True
    try:
        return base64.b64decode(v, validate=True).decode() == value
    except (ValueError, UnicodeDecodeError):
        return False


def old_limit_run() -> dict:
    """The same creates against the previous limit of 100 per schema."""
    store = LocalSecrets(schema_limit=OLD_SCHEMA_LIMIT)
    refused = 0
    for n in names():
        try:
            store.create("workspace", SCHEMA, n, "x", "")
        except ApiError:
            refused += 1
    stores_fully_covered = sum(all(f"{s}_{sup}" in store.items for sup in SUPPLIERS) for s in STORES)
    return {"created": len(store.items), "refused": refused, "stores_fully_covered": stores_fully_covered}


def summarise(run: dict) -> dict:
    old = old_limit_run()
    return {
        "stores": len(STORES), "suppliers": len(SUPPLIERS), "secrets": len(names()),
        "schema_limit": {"before": OLD_SCHEMA_LIMIT, "now": SCHEMA_LIMIT},
        "metastore_limit": {"before": 1000, "now": METASTORE_LIMIT},
        "steps": run["steps"],
        "old_limit": old,
        "outcomes": [s["outcome"] for s in run["steps"]],
    }


# ---------------------------------------------------------------- Databricks REST
def _host() -> str:
    return os.environ["DATABRICKS_HOST"].rstrip("/").removeprefix("https://")


def _request(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Authorization": f"Bearer {os.environ['DATABRICKS_TOKEN']}", "Content-Type": "application/json"}
    req = urllib.request.Request(f"{SCHEME}://{_host()}{path}", method=method, data=data, headers=h)
    for attempt in range(4):
        try:
            r = urllib.request.urlopen(req, timeout=60)
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            return e.code, e.read()


def _uc(method: str, path: str, body: dict | None = None, ok=(200,)) -> dict:
    s, raw = _request(method, path, body)
    if s not in ok:
        try:
            code = json.loads(raw).get("error_code", "")
        except ValueError:
            code = ""
        raise ApiError(s, code)
    return json.loads(raw) if raw.strip() else {}


BASE = "/api/2.1/unity-catalog/secrets"


class UcSecrets:
    def create(self, catalog, schema, name, value, comment):
        _uc("POST", BASE, {"catalog_name": catalog, "schema_name": schema, "name": name, "value": value,
                           "comment": comment})

    def list(self, catalog, schema, page_token=None):
        q = {"catalog_name": catalog, "schema_name": schema, "page_size": PAGE}
        if page_token:
            q["page_token"] = page_token
        out = _uc("GET", f"{BASE}?{urllib.parse.urlencode(q)}")
        return out.get("secrets", []), out.get("next_page_token") or None

    def get(self, full_name, include_value=False):
        q = "?include_value=true" if include_value else ""
        return _uc("GET", f"{BASE}/{urllib.parse.quote(full_name)}{q}")

    def update(self, full_name, value):
        _uc("PATCH", f"{BASE}/{urllib.parse.quote(full_name)}?update_mask=*", {"value": value})

    def delete(self, full_name):
        _uc("DELETE", f"{BASE}/{urllib.parse.quote(full_name)}", ok=(200, 204))


NOT_AVAILABLE = ("FEATURE_DISABLED", "NOT_IMPLEMENTED", "ENDPOINT_NOT_FOUND", "PERMISSION_DENIED")


def run_databricks() -> dict | None:
    assignment = _uc("GET", "/api/2.1/unity-catalog/current-metastore-assignment")
    catalog = assignment.get("default_catalog_name") or "workspace"
    schema = f"{catalog}.{SCHEMA}"
    _uc("DELETE", f"/api/2.1/unity-catalog/schemas/{schema}?force=true", ok=(200, 204, 404))  # interrupted run
    _uc("POST", "/api/2.1/unity-catalog/schemas", {"name": SCHEMA, "catalog_name": catalog,
                                                    "comment": "cloud-microfeatures day 68 scratch"}, ok=(200, 409))
    store = UcSecrets()
    try:
        try:
            store.list(catalog, SCHEMA)
        except ApiError as e:
            if e.status in (403, 404, 501) or e.code in NOT_AVAILABLE:
                print(f"::warning title=Databricks day 68::Unity Catalog secrets API not available in this workspace "
                      f"({e.status} {e.code}); verified locally only")
                return None
            raise
        return scenario(store, catalog)
    finally:
        for n in names():  # leave nothing behind, even after a failure part-way
            try:
                store.delete(f"{schema}.{n}")
            except ApiError:
                pass
        try:
            _uc("DELETE", f"/api/2.1/unity-catalog/schemas/{schema}?force=true", ok=(200, 204, 404))
        except ApiError as e:
            print(f"::warning title=Databricks day 68 cleanup::schema delete returned {e}")


def main(argv) -> int:
    local = summarise(scenario(LocalSecrets(), "workspace"))
    if "--databricks" not in argv:
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "In-memory model of the documented rules (local) / Unity Catalog secrets REST API (cloud)",
             **local}, indent=2) + "\n")
        print(json.dumps(local["outcomes"]))
        return 0
    try:
        run = run_databricks()
    except ApiError as e:
        print(f"::error title=Databricks day 68::Unity Catalog REST call failed: {e}")
        return 1
    if run is None:
        return 0
    cloud = summarise(run)
    def key(steps):  # outcomes and counts; page sizes are the server's choice
        return [{k: v for k, v in x.items() if k != "pages"} for x in steps]

    if key(cloud["steps"]) != key(local["steps"]):
        diff = [c for c, l in zip(key(cloud["steps"]), key(local["steps"])) if c != l]
        print(f"::error title=Databricks day 68: differs from local::{json.dumps(diff)[:700]}")
        return 1
    s = {x["step"]: x for x in cloud["steps"]}
    print("::notice title=Databricks day 68: UC secrets::"
          f"{s['create 150 secrets in one schema']['created']} secrets in one schema "
          f"({s['create 150 secrets in one schema']['past_old_limit']} past the old limit of 100); listed in "
          f"{s['list in pages of 100']['pages']} pages without values; value read back by hash; "
          f"{s['rotate the produce-distributor secrets']['rotated']} rotated; duplicate refused; all deleted = local")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
