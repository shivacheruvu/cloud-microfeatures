"""Day 71 Databricks: a service principal OAuth secret scoped to `sql`. The scenario passes against the local model,
result.json is current, and the REST client sends the documented requests (SCIM, secrets proxy with `scopes` and
`lifetime`, client-credentials token request with `scope`), masks secret values and cleans up: checked against a fake
workspace server, no credentials."""
import base64
import importlib.util
import json
import urllib.parse
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-71-price-board-scoped-secret"
spec = importlib.util.spec_from_file_location("day71_scoped", FEATURE / "scoped_secret.py")
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_is_current_and_headlines():
    run = ss.scenario(ss.LocalWorkspace())
    assert {k: v for k, v in RESULT.items() if k != "engine"} == ss.summarise(run)
    assert RESULT["outcomes"] == ["ok"] * 8
    p = RESULT["probes_local_model"]
    assert p["scoped_sql_token"] == {"jobs": 403, "sql_warehouses": 200}
    assert p["scoped_all_apis_request"]["error"] == "invalid_scope"
    assert p["control_all_apis_token"] == {"token_status": 200, "jobs_status": 200}
    # nothing secret ends up in result.json
    assert not any(m in json.dumps(RESULT) for m in run["masks"])


def test_scope_rules_of_the_model():
    ws = ss.LocalWorkspace()
    sp = ws.create_sp("x")
    sec = ws.create_secret(sp["id"], "60s", ["sql"])
    assert ws.token(sp["applicationId"], sec["secret"], "sql jobs")[0] == 400
    assert ws.token(sp["applicationId"], "wrong", "sql")[0] == 401
    try:
        ws.create_secret(sp["id"], f"{366 * 86400}s", None)
        raise AssertionError("lifetime over 365 days must be refused")
    except ss.ApiError as e:
        assert e.code == "INVALID_PARAMETER_VALUE"


class FakeWorkspace:
    """The workspace endpoints the cloud run uses, backed by the local model."""

    def __init__(self, scim_refused=False):
        self.m = ss.LocalWorkspace()
        self.calls = []
        self.secret_values = []
        self.scim_refused = scim_refused
        self.m.create_sp(ss.SP_NAME)  # a leftover from an "interrupted" earlier run

    def __call__(self, method, path, *, body=None, form=None, bearer=None, basic=None):
        u = urllib.parse.urlparse(path)
        p, q = u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        self.calls.append((method, p, body, form))
        if p == ss.SCIM_SP and method == "POST":
            if self.scim_refused:
                return 403, b'{"error_code": "PERMISSION_DENIED", "message": "no"}'
            assert body["entitlements"] == [{"value": "workspace-access"}]
            return 201, json.dumps(self.m.create_sp(body["displayName"])).encode()
        if p == ss.SCIM_SP and method == "GET":
            name = q["filter"].split('"')[1]
            return 200, json.dumps({"Resources": self.m.find_sps(name)}).encode()
        if p.startswith(ss.SCIM_SP + "/") and method == "DELETE":
            try:
                self.m.delete_sp(p.rsplit("/", 1)[1])
                return 204, b""
            except ss.ApiError:
                return 404, b"{}"
        if p.startswith("/api/2.0/accounts/servicePrincipals/"):
            parts = p.split("/")
            sp_id = parts[5]
            if method == "POST":
                j = self.m.create_secret(sp_id, body["lifetime"], body.get("scopes"))
                self.secret_values.append(j["secret"])
                return 200, json.dumps(j).encode()
            if method == "GET":
                return 200, json.dumps({"secrets": self.m.list_secrets(sp_id)}).encode()
            if method == "DELETE":
                self.m.delete_secret(sp_id, parts[-1])
                return 200, b"{}"
        if p == ss.TOKEN:
            assert form["grant_type"] == "client_credentials" and basic
            s, b = self.m.token(basic[0], basic[1], form["scope"])
            return s, json.dumps(b).encode()
        if method == "GET" and bearer:
            return self.m.call(bearer, path), b"{}"
        return 404, b'{"error_code": "ENDPOINT_NOT_FOUND"}'


def test_rest_client_matches_local_and_cleans_up(monkeypatch, capsys):
    fake = FakeWorkspace()
    monkeypatch.setattr(ss, "_call", fake)
    monkeypatch.setenv("DATABRICKS_HOST", "https://example.invalid")
    monkeypatch.setenv("DATABRICKS_TOKEN", "unused")
    assert ss.main(["x", "--databricks"]) == 0
    out = capsys.readouterr().out
    assert "differs from local" not in out and "scoped OAuth secret" in out
    secret_posts = [b for m, p, b, f in fake.calls if m == "POST" and "credentials/secrets" in p]
    assert secret_posts == [{"lifetime": "3600s", "scopes": ["sql"]}, {"lifetime": "3600s"}]
    assert fake.m.sps == {} and fake.m.secrets == {}
    # every secret and token value is masked before anything else could print it, and never printed otherwise
    assert len(fake.secret_values) == 2 and len(fake.m.tokens) == 2
    for value in fake.secret_values + list(fake.m.tokens):
        assert f"::add-mask::{value}" in out
        assert out.count(value) == 1


def test_refused_workspace_warns_and_leaves_nothing(monkeypatch, capsys):
    fake = FakeWorkspace(scim_refused=True)
    monkeypatch.setattr(ss, "_call", fake)
    monkeypatch.setenv("DATABRICKS_HOST", "https://example.invalid")
    monkeypatch.setenv("DATABRICKS_TOKEN", "unused")
    assert ss.main(["x", "--databricks"]) == 0
    out = capsys.readouterr().out
    assert "::warning title=Databricks day 71::" in out
    assert fake.m.sps == {}


def test_safe_hides_host_and_ids(monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc-1.cloud.databricks.com")
    msg = ss._safe("sp 1234567 at dbc-1.cloud.databricks.com app 0b1c2d3e-1111-2222-3333-444455556666")
    assert "dbc-1" not in msg and "1234567" not in msg and "0b1c2d3e" not in msg
