"""Day 69 (Databricks): supplier connections that reference Unity Catalog secrets instead of plaintext passwords.

  python supplier_connections.py --local        # the scenario against an in-memory model of the documented rules;
                                                # writes result.json
  python supplier_connections.py --databricks   # the same scenario against the Unity Catalog secrets and connections
                                                # REST APIs; every step's outcome must equal the local run

Scenario: three grocery suppliers each get a Unity Catalog secret (dairy co-op Postgres password, bakery MySQL
password, produce distributor HTTP bearer token) and a Unity Catalog connection whose credential option is a
reference, `{{secrets/<catalog>.<schema>.<secret>}}`, never the value. The connection metadata must never contain the
value; rotating the three secrets must need no connection update (values are read at run time); everything is
deleted at the end. No SQL warehouse or cluster is needed: everything is Unity Catalog REST. Values are random per run,
never printed or written; the workspace hostname is never printed.
"""
from __future__ import annotations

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
SCHEMA = "microfeatures_day69"
PREFIX = "microfeatures_day69_"
SCHEME = "https"  # tests point the client at a local transport

# supplier -> connection type, plain options, the option that holds the credential, secret name, comment
SUPPLIERS = {
    "dairy_coop": {"type": "POSTGRESQL", "options": {"host": "orders.dairy-coop.example", "port": "5432",
                                                     "user": "grocery_reader"},
                   "credential": "password", "secret": "dairy_coop_pg_password",
                   "comment": "Dairy co-op order database (read-only user)"},
    "bakery": {"type": "MYSQL", "options": {"host": "standing-orders.bakery.example", "port": "3306",
                                            "user": "grocery_reader"},
               "credential": "password", "secret": "bakery_mysql_password",
               "comment": "Bakery standing-order database"},
    "produce_dist": {"type": "HTTP", "options": {"host": "https://edi.produce-dist.example", "port": "443",
                                                 "base_path": "/v2"},
                     "credential": "bearer_token", "secret": "produce_dist_edi_token",
                     "comment": "Produce distributor EDI gateway"},
}


def ref(catalog: str, secret: str) -> str:
    """The documented reference form for a Unity Catalog secret inside connection options."""
    return "{{secrets/" + f"{catalog}.{SCHEMA}.{secret}" + "}}"


def conn_name(supplier: str) -> str:
    return PREFIX + supplier


class ApiError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(f"{status} {code}")
        self.status, self.code = status, code


# ---------------------------------------------------------------- local model of the documented behaviour
class LocalUc:
    """In-memory Unity Catalog secrets + connections. Connection options keep the reference string; credential
    options are never returned by GET (the documented masking of sensitive options); a reference is resolved only
    when the connection is used, so a rotated secret is picked up without touching the connection."""

    SENSITIVE = {"password", "bearer_token", "client_secret"}

    def __init__(self):
        self.secrets: dict[str, str] = {}
        self.connections: dict[str, dict] = {}
        self.clock = 0

    def _tick(self) -> int:
        self.clock += 1
        return self.clock

    # secrets
    def create_secret(self, catalog, schema, name, value, comment):
        full = f"{catalog}.{schema}.{name}"
        if full in self.secrets:
            raise ApiError(409, "RESOURCE_ALREADY_EXISTS")
        self.secrets[full] = value

    def update_secret(self, full_name, value):
        if full_name not in self.secrets:
            raise ApiError(404, "RESOURCE_DOES_NOT_EXIST")
        self.secrets[full_name] = value

    def delete_secret(self, full_name):
        if self.secrets.pop(full_name, None) is None:
            raise ApiError(404, "RESOURCE_DOES_NOT_EXIST")

    # connections
    def create_connection(self, name, ctype, options, comment):
        if name in self.connections:
            raise ApiError(409, "CONNECTION_ALREADY_EXISTS")
        t = self._tick()
        self.connections[name] = {"name": name, "connection_type": ctype, "options": dict(options),
                                  "comment": comment, "updated_at": t}

    def get_connection(self, name) -> dict:
        if name not in self.connections:
            raise ApiError(404, "CONNECTION_DOES_NOT_EXIST")
        c = self.connections[name]
        return {**c, "options": {k: v for k, v in c["options"].items() if k not in self.SENSITIVE}}

    def delete_connection(self, name):
        if self.connections.pop(name, None) is None:
            raise ApiError(404, "CONNECTION_DOES_NOT_EXIST")

    def list_connection_names(self) -> list[str]:
        return sorted(self.connections)

    def list_secret_names(self, catalog, schema) -> list[str]:
        return sorted(k for k in self.secrets if k.startswith(f"{catalog}.{schema}."))

    # local only: what the connection would hand the driver at run time
    def resolve(self, name, option) -> str:
        v = self.connections[name]["options"][option]
        if v.startswith("{{secrets/") and v.endswith("}}"):
            return self.secrets[v[len("{{secrets/"):-2]]
        return v


# ---------------------------------------------------------------- the scenario (same code for local and cloud)
def scenario(uc, catalog: str, rng=pysecrets.token_urlsafe) -> dict:
    steps = []

    def step(name, outcome, **extra):
        steps.append({"step": name, "outcome": outcome, **extra})

    values = {s: rng(24) for s in SUPPLIERS}
    for s, spec in SUPPLIERS.items():
        uc.create_secret(catalog, SCHEMA, spec["secret"], values[s], spec["comment"])
    step("create 3 supplier secrets", "ok" if len(uc.list_secret_names(catalog, SCHEMA)) == 3 else "mismatch",
         secrets=len(uc.list_secret_names(catalog, SCHEMA)))

    created = 0
    for s, spec in SUPPLIERS.items():
        opts = {**spec["options"], spec["credential"]: ref(catalog, spec["secret"])}
        uc.create_connection(conn_name(s), spec["type"], opts, spec["comment"])
        created += 1
    mine = [n for n in uc.list_connection_names() if n.startswith(PREFIX)]
    step("create 3 connections with secret references", "ok" if sorted(mine) == sorted(map(conn_name, SUPPLIERS))
         else "mismatch", connections=len(mine), types=sorted({v["type"] for v in SUPPLIERS.values()}))

    before = {s: uc.get_connection(conn_name(s)) for s in SUPPLIERS}
    leaked = sum(any(v in json.dumps(before[x]) for v in values.values()) for x in SUPPLIERS)
    step("connection metadata never carries a secret value", "ok" if leaked == 0 else "mismatch",
         connections_checked=len(before), values_found=leaked)

    for s, spec in SUPPLIERS.items():
        values[s] = rng(24)
        uc.update_secret(f"{catalog}.{SCHEMA}.{spec['secret']}", values[s])
    after = {s: uc.get_connection(conn_name(s)) for s in SUPPLIERS}
    untouched = sum(after[s].get("updated_at") == before[s].get("updated_at") for s in SUPPLIERS)
    leaked = sum(any(v in json.dumps(after[x]) for v in values.values()) for x in SUPPLIERS)
    step("rotate 3 secrets with no connection update", "ok" if untouched == 3 and leaked == 0 else "mismatch",
         rotated=3, connections_updated=3 - untouched)

    deleted = 0
    for s, spec in SUPPLIERS.items():
        uc.delete_connection(conn_name(s))
        uc.delete_secret(f"{catalog}.{SCHEMA}.{spec['secret']}")
        deleted += 1
    left = [n for n in uc.list_connection_names() if n.startswith(PREFIX)] + uc.list_secret_names(catalog, SCHEMA)
    step("delete connections and secrets", "ok" if deleted == 3 and not left else "mismatch",
         deleted=deleted, left=len(left))
    return {"steps": steps}


def local_resolution() -> dict:
    """Local only (using a connection needs compute): the reference resolves to the current value at use time, so
    the rotated value is what the driver would get, with zero connection updates. A plaintext connection would need
    one update per rotation and keeps the value in its own options."""
    uc = LocalUc()
    uc.create_secret("workspace", SCHEMA, "s", "v1", "")
    uc.create_connection("c", "POSTGRESQL", {"host": "h", "port": "5432", "user": "u",
                                             "password": ref("workspace", "s")}, "")
    first = uc.resolve("c", "password")
    uc.update_secret(f"workspace.{SCHEMA}.s", "v2")
    second = uc.resolve("c", "password")
    return {"resolves_to_current_value": first == "v1" and second == "v2",
            "connection_updates_per_rotation": {"secret_reference": 0, "plaintext": 1}}


def summarise(run: dict) -> dict:
    return {
        "suppliers": len(SUPPLIERS),
        "connection_types": sorted({v["type"] for v in SUPPLIERS.values()}),
        "reference_form": "{{secrets/<catalog>.<schema>.<secret>}}",
        "steps": run["steps"],
        "local_resolution": local_resolution(),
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


SECRETS = "/api/2.1/unity-catalog/secrets"
CONNECTIONS = "/api/2.1/unity-catalog/connections"


class RestUc:
    def create_secret(self, catalog, schema, name, value, comment):
        _uc("POST", SECRETS, {"catalog_name": catalog, "schema_name": schema, "name": name, "value": value,
                              "comment": comment})

    def update_secret(self, full_name, value):
        _uc("PATCH", f"{SECRETS}/{urllib.parse.quote(full_name)}?update_mask=*", {"value": value})

    def delete_secret(self, full_name):
        _uc("DELETE", f"{SECRETS}/{urllib.parse.quote(full_name)}", ok=(200, 204))

    def list_secret_names(self, catalog, schema) -> list[str]:
        out, token = [], None
        for _ in range(10):
            q = {"catalog_name": catalog, "schema_name": schema, "page_size": 100}
            if token:
                q["page_token"] = token
            page = _uc("GET", f"{SECRETS}?{urllib.parse.urlencode(q)}")
            out += [x.get("full_name") or f"{catalog}.{schema}.{x['name']}" for x in page.get("secrets", [])]
            token = page.get("next_page_token")
            if not token:
                break
        return sorted(out)

    def create_connection(self, name, ctype, options, comment):
        _uc("POST", CONNECTIONS, {"name": name, "connection_type": ctype, "options": options, "comment": comment})

    def get_connection(self, name) -> dict:
        return _uc("GET", f"{CONNECTIONS}/{urllib.parse.quote(name)}")

    def delete_connection(self, name):
        _uc("DELETE", f"{CONNECTIONS}/{urllib.parse.quote(name)}", ok=(200, 204))

    def list_connection_names(self) -> list[str]:
        out, token = [], None
        for _ in range(20):
            q = {"max_results": 100}
            if token:
                q["page_token"] = token
            page = _uc("GET", f"{CONNECTIONS}?{urllib.parse.urlencode(q)}")
            out += [c["name"] for c in page.get("connections", [])]
            token = page.get("next_page_token")
            if not token:
                break
        return sorted(out)


NOT_AVAILABLE = ("FEATURE_DISABLED", "NOT_IMPLEMENTED", "ENDPOINT_NOT_FOUND", "PERMISSION_DENIED")


def _cleanup(uc: RestUc, catalog: str):
    for s, spec in SUPPLIERS.items():
        for fn in (lambda: uc.delete_connection(conn_name(s)),
                   lambda: uc.delete_secret(f"{catalog}.{SCHEMA}.{spec['secret']}")):
            try:
                fn()
            except ApiError:
                pass


def run_databricks() -> dict | None:
    assignment = _uc("GET", "/api/2.1/unity-catalog/current-metastore-assignment")
    catalog = assignment.get("default_catalog_name") or "workspace"
    uc = RestUc()
    _cleanup(uc, catalog)  # an interrupted earlier run
    _uc("DELETE", f"/api/2.1/unity-catalog/schemas/{catalog}.{SCHEMA}?force=true", ok=(200, 204, 404))
    _uc("POST", "/api/2.1/unity-catalog/schemas", {"name": SCHEMA, "catalog_name": catalog,
                                                    "comment": "cloud-microfeatures day 69 scratch"}, ok=(200, 409))
    try:
        try:
            uc.list_secret_names(catalog, SCHEMA)
            uc.list_connection_names()
        except ApiError as e:
            if e.status in (403, 404, 501) or e.code in NOT_AVAILABLE:
                print(f"::warning title=Databricks day 69::Unity Catalog secrets or connections API not available in "
                      f"this workspace ({e.status} {e.code}); verified locally only")
                return None
            raise
        try:
            return scenario(uc, catalog)
        except ApiError as e:
            if e.status in (403, 501) or e.code in NOT_AVAILABLE:
                print(f"::warning title=Databricks day 69::creating connections is not allowed in this workspace "
                      f"({e.status} {e.code}); verified locally only")
                return None
            raise
    finally:
        _cleanup(uc, catalog)
        try:
            _uc("DELETE", f"/api/2.1/unity-catalog/schemas/{catalog}.{SCHEMA}?force=true", ok=(200, 204, 404))
        except ApiError as e:
            print(f"::warning title=Databricks day 69 cleanup::schema delete returned {e}")


def main(argv) -> int:
    local = summarise(scenario(LocalUc(), "workspace"))
    if "--databricks" not in argv:
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "In-memory model of the documented rules (local) / Unity Catalog secrets + connections REST "
                       "API (cloud)", **local}, indent=2) + "\n")
        print(json.dumps(local["outcomes"]))
        return 0
    try:
        run = run_databricks()
    except ApiError as e:
        print(f"::error title=Databricks day 69::Unity Catalog REST call failed: {e}")
        return 1
    if run is None:
        return 0
    if run["steps"] != local["steps"]:
        diff = [c for c, l in zip(run["steps"], local["steps"]) if c != l]
        print(f"::error title=Databricks day 69: differs from local::{json.dumps(diff)[:700]}")
        return 1
    s = {x["step"]: x for x in run["steps"]}
    print("::notice title=Databricks day 69: UC secrets in connections::"
          f"{s['create 3 connections with secret references']['connections']} connections "
          f"({', '.join(s['create 3 connections with secret references']['types'])}) reference UC secrets; "
          f"no secret value in any connection's metadata; 3 secrets rotated with "
          f"{s['rotate 3 secrets with no connection update']['connections_updated']} connection updates; "
          "all deleted = local")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
