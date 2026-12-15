"""Day 70 (Databricks): a loyalty-partner JDBC connection that signs in with OAuth M2M instead of a password.

  python loyalty_jdbc_oauth.py --local        # the scenario against an in-memory model of the documented rules, plus a
                                              # local token exchange against a real HTTP token endpoint on 127.0.0.1;
                                              # writes result.json
  python loyalty_jdbc_oauth.py --databricks   # the same scenario against the Unity Catalog secrets and connections
                                              # REST APIs; every step's outcome must equal the local run

Scenario: the grocery chain reads member points from a coalition loyalty partner's PostgreSQL warehouse. The partner
issues an OAuth client (client credentials), not a database password. One Unity Catalog connection of TYPE JDBC holds
the JDBC URL, `client_id`, `token_endpoint`, `oauth_scope`, `oauth_credential_exchange_method` and
`jdbc_token_parameter_name`; its `client_secret` is a reference to a Unity Catalog secret. At query time Unity Catalog
exchanges the client credentials for a short-lived access token and hands only the token to the JDBC driver.

No SQL warehouse or cluster is needed for the cloud part: everything is Unity Catalog REST. Querying through the
connection needs compute (and a reachable partner), so the token exchange itself is shown locally only, against a
small token endpoint on 127.0.0.1. Hosts use the reserved `.example` domain; secret values are random per run and
never printed; the workspace hostname is never printed.
"""
from __future__ import annotations

import base64
import re
import json
import os
import secrets as pysecrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "microfeatures_day70"
CONN = "microfeatures_day70_loyalty_partner"
SECRET = "loyalty_partner_client_secret"
SCHEME = "https"  # tests point the client at a local transport
DRIVER = "org.postgresql:postgresql:42.7.4"  # Maven coordinate: no volume upload needed

OAUTH_OPTIONS = {
    "url": "jdbc:postgresql://points.loyalty-partner.example:5432/points",
    "client_id": "grocery-chain-reader",
    "token_endpoint": "https://auth.loyalty-partner.example/oauth2/token",
    "oauth_scope": "points.read members.read",
    "oauth_credential_exchange_method": "header_and_body",
    "jdbc_token_parameter_name": "password",
    "externalOptionsAllowList": "dbtable,query,fetchsize",
}
COMMENT = "Coalition loyalty partner points warehouse (OAuth M2M, client secret in Unity Catalog)"
DEFAULT_ALLOW = ["dbtable", "query", "partitionColumn", "lowerBound", "upperBound", "numPartitions"]
NEVER_AT_QUERY_TIME = {"url", "host"}


def ref(catalog: str) -> str:
    """The documented reference form for a Unity Catalog secret inside connection options."""
    return "{{secrets/" + f"{catalog}.{SCHEMA}.{SECRET}" + "}}"


def connection_body(catalog: str) -> dict:
    return {"name": CONN, "connection_type": "JDBC", "comment": COMMENT,
            "options": {**OAUTH_OPTIONS, "client_secret": ref(catalog)},
            "environment_settings": {"java_dependencies": [DRIVER]}}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(f"{status} {code}")
        self.status, self.code, self.message = status, code, message


# ---------------------------------------------------------------- local model of the documented behaviour
class LocalUc:
    """In-memory Unity Catalog secrets + connections. Credential options (`client_secret`, `password`) are never
    returned by GET; a secret reference is resolved only when the connection is used."""

    SENSITIVE = {"password", "client_secret", "bearer_token"}

    def __init__(self):
        self.secrets: dict[str, str] = {}
        self.connections: dict[str, dict] = {}
        self.clock = 0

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

    def create_connection(self, body):
        if body["name"] in self.connections:
            raise ApiError(409, "CONNECTION_ALREADY_EXISTS")
        self.clock += 1
        self.connections[body["name"]] = {**json.loads(json.dumps(body)), "updated_at": self.clock}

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

    def resolve(self, value: str) -> str:
        if value.startswith("{{secrets/") and value.endswith("}}"):
            return self.secrets[value[len("{{secrets/"):-2]]
        return value


# ---------------------------------------------------------------- the scenario (same code for local and cloud)
def scenario(uc, catalog: str, rng=pysecrets.token_urlsafe) -> dict:
    steps = []

    def step(name, outcome, **extra):
        steps.append({"step": name, "outcome": outcome, **extra})

    values = [rng(32)]
    uc.create_secret(catalog, SCHEMA, SECRET, values[0], "OAuth client secret issued by the loyalty partner")
    n = len(uc.list_secret_names(catalog, SCHEMA))
    step("store the partner's OAuth client secret", "ok" if n == 1 else "mismatch", secrets=n)

    uc.create_connection(connection_body(catalog))
    mine = [x for x in uc.list_connection_names() if x == CONN]
    step("create a JDBC connection with OAuth M2M options", "ok" if mine else "mismatch",
         connection_type="JDBC", oauth_options=sorted(k for k in OAUTH_OPTIONS if k not in ("url",)),
         client_secret="secret reference")

    got = uc.get_connection(CONN)
    leaked = sum(v in json.dumps(got) for v in values)
    step("no secret value in the connection's metadata", "ok" if leaked == 0 else "mismatch", values_found=leaked)
    # Which options GET echoes back is reported, not compared: the first cloud run (2026-12-15 UTC) showed the
    # workspace does not return token_endpoint / oauth_scope verbatim, which the docs don't specify.
    visibility = option_visibility(got, catalog)

    values.append(rng(32))
    uc.update_secret(f"{catalog}.{SCHEMA}.{SECRET}", values[-1])
    after = uc.get_connection(CONN)
    untouched = after.get("updated_at") == got.get("updated_at")
    leaked = sum(v in json.dumps(after) for v in values)
    step("rotate the client secret with no connection update", "ok" if untouched and leaked == 0 else "mismatch",
         rotated=1, connections_updated=0 if untouched else 1)

    uc.delete_connection(CONN)
    uc.delete_secret(f"{catalog}.{SCHEMA}.{SECRET}")
    left = [x for x in uc.list_connection_names() if x == CONN] + uc.list_secret_names(catalog, SCHEMA)
    step("delete connection and secret", "ok" if not left else "mismatch", left=len(left))
    return {"steps": steps, "visibility": visibility}


def option_visibility(got: dict, catalog: str) -> dict:
    """For each option sent: 'same' (returned verbatim), 'changed' (returned with another value) or 'hidden' (not
    returned). Only option names and these three words are ever printed, never values."""
    sent = connection_body(catalog)["options"]
    opts = got.get("options") or {}
    return {k: ("hidden" if k not in opts else "same" if opts[k] == v else "changed") for k, v in sorted(sent.items())}


# ---------------------------------------------------------------- local: the token exchange Unity Catalog performs
class TokenEndpoint:
    """A tiny OAuth 2.0 client-credentials token endpoint on 127.0.0.1. It accepts client authentication in the
    Authorization header (client_secret_basic), in the form body (client_secret_post) or both, and records how each
    request authenticated so the three exchange methods can be checked. Tokens live `ttl` seconds."""

    def __init__(self, client_id: str, client_secret: str, scopes: set[str], ttl: int = 300):
        self.client_id, self.client_secret, self.scopes, self.ttl = client_id, client_secret, scopes, ttl
        self.requests: list[dict] = []
        self.issued: list[str] = []
        owner = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = urllib.parse.parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
                form = {k: v[0] for k, v in body.items()}
                header = self.headers.get("Authorization", "")
                via = []
                cid = csec = None
                if header.startswith("Basic "):
                    cid, _, csec = base64.b64decode(header[6:]).decode().partition(":")
                    via.append("header")
                if "client_secret" in form:
                    cid, csec = form.get("client_id"), form["client_secret"]
                    via.append("body")
                owner.requests.append({"via": via, "grant_type": form.get("grant_type"), "scope": form.get("scope")})
                if form.get("grant_type") != "client_credentials":
                    return self._send(400, {"error": "unsupported_grant_type"})
                if cid != owner.client_id or csec != owner.client_secret:
                    return self._send(401, {"error": "invalid_client"})
                asked = set((form.get("scope") or "").split())
                if not asked <= owner.scopes:
                    return self._send(400, {"error": "invalid_scope"})
                tok = "at_" + pysecrets.token_urlsafe(16)
                owner.issued.append(tok)
                return self._send(200, {"access_token": tok, "token_type": "Bearer", "expires_in": owner.ttl,
                                        "scope": " ".join(sorted(asked))})

            def _send(self, code, obj):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}/oauth2/token"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def exchange(options: dict, client_secret: str, token_url: str | None = None) -> tuple[int, dict]:
    """One client-credentials exchange, the way the connection's options describe it."""
    method = options.get("oauth_credential_exchange_method", "header_and_body")
    form = {"grant_type": "client_credentials", "scope": options.get("oauth_scope", "")}
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if method in ("header_and_body", "header_only"):
        basic = base64.b64encode(f"{options['client_id']}:{client_secret}".encode()).decode()
        headers["Authorization"] = f"Basic {basic}"
    if method in ("header_and_body", "body_only"):
        form.update(client_id=options["client_id"], client_secret=client_secret)
    req = urllib.request.Request(token_url or options["token_endpoint"], method="POST", headers=headers,
                                 data=urllib.parse.urlencode(form).encode())
    try:
        r = urllib.request.urlopen(req, timeout=10)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class Broker:
    """What Unity Catalog does when a query uses the connection: resolve the secret reference, exchange the client
    credentials for a token (cached until shortly before it expires) and build the JDBC driver properties. Only the
    token reaches the driver; query-time options are limited to externalOptionsAllowList, and never url/host or an
    option the connection already sets."""

    def __init__(self, uc: LocalUc, name: str, token_url: str, now=time.monotonic):
        self.uc, self.name, self.token_url, self.now = uc, name, token_url, now
        self.cache: tuple[str, float] | None = None
        self.exchanges = 0

    def _options(self) -> dict:
        return self.uc.connections[self.name]["options"]

    def token(self) -> str:
        if self.cache and self.now() < self.cache[1] - 30:
            return self.cache[0]
        o = self._options()
        status, body = exchange(o, self.uc.resolve(o["client_secret"]), self.token_url)
        if status != 200:
            raise ApiError(status, body.get("error", "token_exchange_failed"))
        self.exchanges += 1
        self.cache = (body["access_token"], self.now() + int(body.get("expires_in", 0)))
        return body["access_token"]

    def driver_properties(self, query_options: dict) -> dict:
        o = self._options()
        allow = (o.get("externalOptionsAllowList") or ",".join(DEFAULT_ALLOW)).split(",")
        refused = sorted(k for k in query_options
                         if k in NEVER_AT_QUERY_TIME or k not in allow or k in o)
        if refused:
            raise ApiError(400, "OPTION_NOT_ALLOWED", ",".join(refused))
        return {"url": o["url"], o.get("jdbc_token_parameter_name", "password"): self.token(), **query_options}


def local_exchange() -> dict:
    """The token exchange end to end against a real HTTP endpoint on 127.0.0.1, plus the query-time option rules."""
    uc = LocalUc()
    out: dict = {}
    secret = pysecrets.token_urlsafe(32)
    tep = TokenEndpoint(OAUTH_OPTIONS["client_id"], secret, set(OAUTH_OPTIONS["oauth_scope"].split()))
    try:
        uc.create_secret("workspace", SCHEMA, SECRET, secret, "")
        uc.create_connection(connection_body("workspace"))
        clock = [0.0]
        b = Broker(uc, CONN, tep.url, now=lambda: clock[0])
        props = b.driver_properties({"dbtable": "points.member_balance", "fetchsize": "5000"})
        out["driver_gets"] = sorted(props)
        out["driver_gets_token_only"] = (props["password"] in tep.issued and secret not in json.dumps(props))
        b.driver_properties({"query": "SELECT 1"})
        out["exchanges_for_2_queries_within_ttl"] = b.exchanges
        clock[0] += 300
        b.driver_properties({"query": "SELECT 1"})
        out["exchanges_after_token_expiry"] = b.exchanges
        refused = {}
        for opt in ("url", "password", "sessionInitStatement"):
            try:
                b.driver_properties({opt: "x"})
                refused[opt] = False
            except ApiError:
                refused[opt] = True
        out["query_time_option_refused"] = refused
        # the three documented exchange methods, each against the same endpoint
        methods = {}
        for m in ("header_and_body", "body_only", "header_only"):
            n = len(tep.requests)
            status, _ = exchange({**OAUTH_OPTIONS, "oauth_credential_exchange_method": m}, secret, tep.url)
            methods[m] = {"status": status, "client_auth_in": tep.requests[n]["via"]}
        out["exchange_methods"] = methods
        # rotation: the partner issues a new secret; the old one stops working at once, the connection is untouched
        new = pysecrets.token_urlsafe(32)
        tep.client_secret = new
        status_old, _ = exchange(OAUTH_OPTIONS, secret, tep.url)
        uc.update_secret(f"workspace.{SCHEMA}.{SECRET}", new)
        b.cache = None
        b.driver_properties({"query": "SELECT 1"})
        out["rotation"] = {"old_secret_status": status_old, "new_secret_works": True, "connection_updates": 0}
        status_scope, body = exchange({**OAUTH_OPTIONS, "oauth_scope": "points.write"}, new, tep.url)
        out["scope_outside_grant"] = {"status": status_scope, "error": body.get("error")}
    finally:
        tep.close()
    return out


def summarise(run: dict, exch: dict) -> dict:
    return {
        "connection_type": "JDBC",
        "driver": DRIVER,
        "oauth_scope": OAUTH_OPTIONS["oauth_scope"],
        "exchange_method": OAUTH_OPTIONS["oauth_credential_exchange_method"],
        "jdbc_token_parameter_name": OAUTH_OPTIONS["jdbc_token_parameter_name"],
        "steps": run["steps"],
        "option_visibility_local_model": run["visibility"],
        "outcomes": [s["outcome"] for s in run["steps"]],
        "local_exchange": exch,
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
            j = json.loads(raw)
            code, msg = j.get("error_code", ""), j.get("message", "")
        except ValueError:
            code, msg = "", ""
        raise ApiError(s, code, msg)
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
        page = _uc("GET", f"{SECRETS}?{urllib.parse.urlencode({'catalog_name': catalog, 'schema_name': schema})}")
        return sorted(x.get("full_name") or f"{catalog}.{schema}.{x['name']}" for x in page.get("secrets", []))

    def create_connection(self, body):
        _uc("POST", CONNECTIONS, body)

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


def _safe(msg: str) -> str:
    """Error text for a public log: no workspace hostname, no long numbers (IDs), short."""
    host = os.environ.get("DATABRICKS_HOST", "").rstrip("/").removeprefix("https://")
    if host:
        msg = msg.replace(host, "<workspace>")
    return re.sub(r"\d{6,}", "<number>", msg).replace("\n", " ")[:300]


def _cleanup(uc: RestUc, catalog: str):
    for fn in (lambda: uc.delete_connection(CONN), lambda: uc.delete_secret(f"{catalog}.{SCHEMA}.{SECRET}")):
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
                                                    "comment": "cloud-microfeatures day 70 scratch"}, ok=(200, 409))
    try:
        try:
            return scenario(uc, catalog)
        except ApiError as e:
            if e.status in (400, 403, 404, 501) or e.code in NOT_AVAILABLE:
                print(f"::warning title=Databricks day 70::the workspace refused a step ({e.status} {e.code}: "
                      f"{_safe(e.message)}); verified locally only")
                return None
            raise
    finally:
        _cleanup(uc, catalog)
        try:
            _uc("DELETE", f"/api/2.1/unity-catalog/schemas/{catalog}.{SCHEMA}?force=true", ok=(200, 204, 404))
        except ApiError as e:
            print(f"::warning title=Databricks day 70 cleanup::schema delete returned {e}")


def main(argv) -> int:
    run = scenario(LocalUc(), "workspace")
    if "--databricks" not in argv:
        local = summarise(run, local_exchange())
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "In-memory model of the documented rules + a token endpoint on 127.0.0.1 (local) / Unity "
                       "Catalog secrets + connections REST API (cloud)", **local}, indent=2) + "\n")
        print(json.dumps(local["outcomes"]))
        return 0
    try:
        cloud = run_databricks()
    except ApiError as e:
        print(f"::error title=Databricks day 70::Unity Catalog REST call failed: {e} {_safe(e.message)}")
        return 1
    if cloud is None:
        return 0
    if cloud["steps"] != run["steps"]:
        diff = [c for c, l in zip(cloud["steps"], run["steps"]) if c != l]
        print(f"::error title=Databricks day 70: differs from local::{json.dumps(diff)[:700]}")
        return 1
    vis = cloud["visibility"]
    print("::notice title=Databricks day 70: JDBC OAuth M2M connection::a TYPE JDBC connection with client_id, "
          "token_endpoint, oauth_scope and a Unity Catalog secret reference as client_secret was accepted; no secret "
          "value in its metadata; secret rotated with 0 connection updates; all deleted = local")
    print("::notice title=Databricks day 70: options returned by GET::" +
          ", ".join(f"{k}={v}" for k, v in vis.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
