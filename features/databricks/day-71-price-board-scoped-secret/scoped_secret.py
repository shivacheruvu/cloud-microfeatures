"""Day 71 (Databricks): a store price-board service principal whose OAuth secret is scoped to `sql` only.

  python scoped_secret.py --local        # the scenario against an in-memory model of the documented rules; writes
                                         # result.json
  python scoped_secret.py --databricks   # the same scenario against the workspace (SCIM, service principal secrets,
                                         # /oidc/v1/token, Jobs and SQL warehouses list calls); every compared step's
                                         # outcome must equal the local run

Scenario: every store has a price board that reads shelf prices from a SQL warehouse. It signs in as a service
principal with OAuth M2M. Before scoped secrets, any token minted from that service principal's secret could call every
API the principal may call (jobs, clusters, Unity Catalog, ...). With **scoped OAuth secrets** (GA 2026-12-07) the
secret itself is bound to API scopes, and "a token minted from a scoped secret can't exceed the secret's scopes".

Steps: create the service principal; create a secret scoped to `sql` (1 hour lifetime) and an unscoped control
secret; mint tokens; check that the scoped secret cannot reach the Jobs API (neither with a `sql` token nor by asking
for `all-apis`) while the unscoped control secret can (so the refusal is the scope, not a missing entitlement); delete
both secrets and the service principal.

No SQL warehouse or cluster is needed: nothing is run, only list calls. Secret and token values are random / issued per
run, masked in the GitHub log and never printed; the workspace hostname and IDs are never printed.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets as pysecrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
SP_NAME = "microfeatures-day71-price-board"
SCOPED = ["sql"]
LIFETIME = "3600s"  # the secrets live one hour at most even if cleanup were interrupted
SCHEME = "https"

SCIM_SP = "/api/2.0/preview/scim/v2/ServicePrincipals"
SECRETS = "/api/2.0/accounts/servicePrincipals/{id}/credentials/secrets"  # workspace-level proxy of the account API
TOKEN = "/oidc/v1/token"
JOBS = "/api/2.2/jobs/list?limit=1"
WAREHOUSES = "/api/2.0/sql/warehouses"

# which API scope a probe path needs (the documented scope names)
PROBES = {"jobs": (JOBS, "jobs"), "sql_warehouses": (WAREHOUSES, "sql")}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(f"{status} {code}")
        self.status, self.code, self.message = status, code, message


def ok(status: int) -> bool:
    return 200 <= status < 300


# ---------------------------------------------------------------- local model of the documented behaviour
class LocalWorkspace:
    """Service principals, their OAuth secrets (optionally bound to scopes) and a client-credentials token endpoint.
    A token's scopes are what it asked for (`all-apis` = everything); a token from a scoped secret may only ask for
    scopes inside the secret's scopes, otherwise the request is refused (`invalid_scope`). An API call succeeds when the
    token's scopes cover the API."""

    def __init__(self):
        self.sps: dict[str, dict] = {}
        self.secrets: dict[str, dict] = {}
        self.tokens: dict[str, set[str]] = {}

    def create_sp(self, name: str) -> dict:
        if any(s["displayName"] == name for s in self.sps.values()):
            raise ApiError(409, "RESOURCE_ALREADY_EXISTS")
        sp = {"id": str(len(self.sps) + 1000), "applicationId": str(uuid.uuid4()), "displayName": name}
        self.sps[sp["id"]] = sp
        return sp

    def find_sps(self, name: str) -> list[dict]:
        return [s for s in self.sps.values() if s["displayName"] == name]

    def delete_sp(self, sp_id: str):
        if self.sps.pop(sp_id, None) is None:
            raise ApiError(404, "RESOURCE_DOES_NOT_EXIST")
        for k in [k for k, v in self.secrets.items() if v["sp"] == sp_id]:
            del self.secrets[k]

    def create_secret(self, sp_id: str, lifetime: str, scopes: list[str] | None) -> dict:
        if sp_id not in self.sps:
            raise ApiError(404, "RESOURCE_DOES_NOT_EXIST")
        if int(lifetime.rstrip("s")) > 365 * 86400:
            raise ApiError(400, "INVALID_PARAMETER_VALUE")
        sid = str(len(self.secrets) + 1)
        value = "dose" + pysecrets.token_hex(16)
        self.secrets[sid] = {"sp": sp_id, "value": value, "scopes": list(scopes or [])}
        out = {"id": sid, "secret": value, "status": "ACTIVE"}
        if scopes:
            out["scopes"] = list(scopes)
        return out

    def list_secrets(self, sp_id: str) -> list[dict]:
        return [{"id": k, "status": "ACTIVE"} for k, v in self.secrets.items() if v["sp"] == sp_id]

    def delete_secret(self, sp_id: str, sid: str):
        if self.secrets.get(sid, {}).get("sp") != sp_id:
            raise ApiError(404, "RESOURCE_DOES_NOT_EXIST")
        del self.secrets[sid]

    def token(self, client_id: str, secret: str, scope: str) -> tuple[int, dict]:
        match = [v for v in self.secrets.values()
                 if v["value"] == secret and self.sps.get(v["sp"], {}).get("applicationId") == client_id]
        if not match:
            return 401, {"error": "invalid_client"}
        asked = set(scope.split())
        bound = set(match[0]["scopes"])
        if bound and not asked <= bound:
            return 400, {"error": "invalid_scope"}
        tok = "tok_" + pysecrets.token_hex(12)
        self.tokens[tok] = asked
        return 200, {"access_token": tok, "token_type": "Bearer", "expires_in": 3600, "scope": scope}

    def call(self, token: str, path: str) -> int:
        scopes = self.tokens.get(token)
        if scopes is None:
            return 401
        need = next(s for p, s in PROBES.values() if p == path)
        return 200 if ("all-apis" in scopes or need in scopes) else 403


# ---------------------------------------------------------------- the scenario (same code for local and cloud)
def scenario(ws) -> dict:
    steps, probes, masks = [], {}, []

    def step(name, outcome, **extra):
        steps.append({"step": name, "outcome": outcome, **extra})

    sp = ws.create_sp(SP_NAME)
    step("create the price-board service principal", "ok" if sp.get("applicationId") else "mismatch")
    try:
        scoped = ws.create_secret(sp["id"], LIFETIME, SCOPED)
        masks.append(scoped["secret"])
        echoed = scoped.get("scopes")
        probes["scopes_echoed_on_create"] = echoed
        step("create a secret scoped to sql (1 hour)", "ok" if scoped.get("secret") else "mismatch", scopes=SCOPED)
        control = ws.create_secret(sp["id"], LIFETIME, None)
        masks.append(control["secret"])
        step("create an unscoped control secret (1 hour)", "ok" if control.get("secret") else "mismatch")

        s_sql, b_sql = ws.token(sp["applicationId"], scoped["secret"], "sql")
        step("scoped secret: token for sql is issued", "ok" if s_sql == 200 else "mismatch", status=s_sql)
        t_sql = b_sql.get("access_token")
        if t_sql:
            masks.append(t_sql)
            probes["scoped_sql_token"] = {k: ws.call(t_sql, p) for k, (p, _) in PROBES.items()}

        s_all, b_all = ws.token(sp["applicationId"], scoped["secret"], "all-apis")
        jobs_with_all = None
        if s_all == 200:
            masks.append(b_all["access_token"])
            jobs_with_all = ws.call(b_all["access_token"], JOBS)
        probes["scoped_all_apis_request"] = {"token_status": s_all, "error": b_all.get("error"),
                                             "jobs_status": jobs_with_all}
        jobs_with_sql = probes.get("scoped_sql_token", {}).get("jobs")
        contained = (jobs_with_sql is not None and not ok(jobs_with_sql)
                     and (not ok(s_all) or not ok(jobs_with_all or 0)))
        step("scoped secret cannot reach the Jobs API (sql token, or asking for all-apis)",
             "ok" if contained else "mismatch")

        s_c, b_c = ws.token(sp["applicationId"], control["secret"], "all-apis")
        jobs_c = None
        if s_c == 200:
            masks.append(b_c["access_token"])
            jobs_c = ws.call(b_c["access_token"], JOBS)
        probes["control_all_apis_token"] = {"token_status": s_c, "jobs_status": jobs_c}
        step("unscoped control secret reaches the Jobs API (the refusal is the scope)",
             "ok" if s_c == 200 and ok(jobs_c or 0) else "mismatch")

        for sec in (scoped, control):
            ws.delete_secret(sp["id"], sec["id"])
        left = len(ws.list_secrets(sp["id"]))
        step("delete both secrets", "ok" if left == 0 else "mismatch", left=left)
    finally:
        ws.delete_sp(sp["id"])
    left = len(ws.find_sps(SP_NAME))
    step("delete the service principal", "ok" if left == 0 else "mismatch", left=left)
    return {"steps": steps, "probes": probes, "masks": masks}


def summarise(run: dict) -> dict:
    return {
        "service_principal": SP_NAME,
        "secret_scopes": SCOPED,
        "secret_lifetime": LIFETIME,
        "steps": run["steps"],
        "outcomes": [s["outcome"] for s in run["steps"]],
        "probes_local_model": run["probes"],
    }


# ---------------------------------------------------------------- Databricks REST
def _host() -> str:
    return os.environ["DATABRICKS_HOST"].rstrip("/").removeprefix("https://")


def _call(method: str, path: str, *, body: dict | None = None, form: dict | None = None,
          bearer: str | None = None, basic: tuple[str, str] | None = None) -> tuple[int, bytes]:
    """One HTTP call to the workspace. Tests replace this function with a fake server."""
    headers = {}
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if basic:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
    else:
        headers["Authorization"] = f"Bearer {bearer or os.environ['DATABRICKS_TOKEN']}"
    req = urllib.request.Request(f"{SCHEME}://{_host()}{path}", method=method, data=data, headers=headers)
    for attempt in range(4):
        try:
            r = urllib.request.urlopen(req, timeout=60)
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            return e.code, e.read()


def _json(raw: bytes) -> dict:
    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError:
        return {}


def _api(method: str, path: str, body: dict | None = None, ok_codes=(200, 201)) -> dict:
    s, raw = _call(method, path, body=body)
    if s not in ok_codes:
        j = _json(raw)
        raise ApiError(s, j.get("error_code") or j.get("scimType") or "", j.get("message") or j.get("detail") or "")
    return _json(raw)


class RestWorkspace:
    def create_sp(self, name: str) -> dict:
        j = _api("POST", SCIM_SP, {
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServicePrincipal"],
            "displayName": name, "active": True,
            "entitlements": [{"value": "workspace-access"}]})
        return {"id": j["id"], "applicationId": j["applicationId"], "displayName": j.get("displayName")}

    def find_sps(self, name: str) -> list[dict]:
        q = urllib.parse.urlencode({"filter": f'displayName eq "{name}"'})
        return _api("GET", f"{SCIM_SP}?{q}").get("Resources", []) or []

    def delete_sp(self, sp_id: str):
        _api("DELETE", f"{SCIM_SP}/{sp_id}", ok_codes=(200, 204))

    def create_secret(self, sp_id: str, lifetime: str, scopes: list[str] | None) -> dict:
        body = {"lifetime": lifetime}
        if scopes:
            body["scopes"] = scopes
        return _api("POST", SECRETS.format(id=sp_id), body)

    def list_secrets(self, sp_id: str) -> list[dict]:
        return _api("GET", SECRETS.format(id=sp_id)).get("secrets", []) or []

    def delete_secret(self, sp_id: str, sid: str):
        _api("DELETE", f"{SECRETS.format(id=sp_id)}/{sid}", ok_codes=(200, 204))

    def token(self, client_id: str, secret: str, scope: str) -> tuple[int, dict]:
        s, raw = _call("POST", TOKEN, form={"grant_type": "client_credentials", "scope": scope},
                       basic=(client_id, secret))
        j = _json(raw)
        if s == 200 and j.get("access_token"):
            print(f"::add-mask::{j['access_token']}")
        return s, {k: j[k] for k in ("access_token", "error") if k in j}

    def call(self, token: str, path: str) -> int:
        return _call("GET", path, bearer=token)[0]


NOT_AVAILABLE = ("FEATURE_DISABLED", "NOT_IMPLEMENTED", "ENDPOINT_NOT_FOUND", "PERMISSION_DENIED")


def _safe(msg: str) -> str:
    """Error text for a public log: no workspace hostname, no IDs (UUIDs, long numbers), short."""
    host = os.environ.get("DATABRICKS_HOST", "").rstrip("/").removeprefix("https://")
    if host:
        msg = msg.replace(host, "<workspace>")
    msg = re.sub(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}", "<uuid>", msg)
    return re.sub(r"\d{6,}", "<number>", msg).replace("\n", " ")[:300]


class MaskingRest(RestWorkspace):
    """Masks every secret value in the GitHub log the moment it exists."""

    def create_secret(self, sp_id, lifetime, scopes):
        j = super().create_secret(sp_id, lifetime, scopes)
        if j.get("secret"):
            print(f"::add-mask::{j['secret']}")
        return j


def _cleanup_leftovers(ws: RestWorkspace):
    """An interrupted earlier run: delete any service principal with this name (its secrets go with it)."""
    for sp in ws.find_sps(SP_NAME):
        try:
            ws.delete_sp(sp["id"])
        except ApiError:
            pass


def run_databricks() -> dict | None:
    ws = MaskingRest()
    try:
        _cleanup_leftovers(ws)
        return scenario(ws)
    except ApiError as e:
        if e.status in (400, 401, 403, 404, 501) or e.code in NOT_AVAILABLE:
            print(f"::warning title=Databricks day 71::the workspace refused a step ({e.status} {e.code}: "
                  f"{_safe(e.message)}); verified locally only")
            try:
                _cleanup_leftovers(ws)
            except ApiError:
                pass
            return None
        raise


def main(argv) -> int:
    run = scenario(LocalWorkspace())
    if "--databricks" not in argv:
        local = summarise(run)
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "In-memory model of the documented rules (local) / SCIM + service principal secrets + "
                       "/oidc/v1/token + Jobs and SQL warehouses list APIs (cloud)", **local}, indent=2) + "\n")
        print(json.dumps(local["outcomes"]))
        return 0
    try:
        cloud = run_databricks()
    except ApiError as e:
        print(f"::error title=Databricks day 71::REST call failed: {e} {_safe(e.message)}")
        return 1
    if cloud is None:
        return 0
    p = cloud["probes"]
    print("::notice title=Databricks day 71: what the workspace answered::"
          f"scopes echoed on create={p.get('scopes_echoed_on_create')}; sql token -> {p.get('scoped_sql_token')}; "
          f"scoped secret asking all-apis -> {p.get('scoped_all_apis_request')}; "
          f"control all-apis -> {p.get('control_all_apis_token')}")
    if cloud["steps"] != run["steps"]:
        diff = [c for c, l in zip(cloud["steps"], run["steps"]) if c != l]
        print(f"::error title=Databricks day 71: differs from local::{json.dumps(diff)[:700]}")
        return 1
    print("::notice title=Databricks day 71: scoped OAuth secret::a service principal secret scoped to sql could not "
          "reach the Jobs API (sql token or asking for all-apis), the unscoped control secret could; both secrets "
          "and the service principal deleted = local")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
