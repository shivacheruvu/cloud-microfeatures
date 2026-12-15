"""Day 70 Databricks: a JDBC Unity Catalog connection with OAuth M2M. The scenario passes against the local model,
result.json is current, the local token exchange hands the driver only a token, and the REST client sends the
documented options with a secret reference and cleans up: checked against a fake Unity Catalog server, no
credentials."""
import importlib.util
import json
import urllib.parse
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-70-loyalty-jdbc-oauth-m2m"
spec = importlib.util.spec_from_file_location("day70_jdbc", FEATURE / "loyalty_jdbc_oauth.py")
jo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jo)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_is_current_and_headlines():
    local = jo.summarise(jo.scenario(jo.LocalUc(), "workspace"), jo.local_exchange())
    assert RESULT["option_visibility_local_model"]["client_secret"] == "hidden"
    assert {k: v for k, v in RESULT.items() if k != "engine"} == local
    assert RESULT["outcomes"] == ["ok"] * 5
    ex = RESULT["local_exchange"]
    assert ex["driver_gets_token_only"] is True
    assert ex["exchanges_for_2_queries_within_ttl"] == 1 and ex["exchanges_after_token_expiry"] == 2
    assert all(ex["query_time_option_refused"].values())
    assert {m: v["client_auth_in"] for m, v in ex["exchange_methods"].items()} == {
        "header_and_body": ["header", "body"], "body_only": ["body"], "header_only": ["header"]}
    assert ex["rotation"]["old_secret_status"] == 401
    assert ex["scope_outside_grant"]["error"] == "invalid_scope"


def test_wrong_secret_is_refused_by_the_endpoint():
    tep = jo.TokenEndpoint("c", "right", {"points.read"})
    try:
        status, body = jo.exchange({"client_id": "c", "oauth_scope": "points.read"}, "wrong", tep.url)
        assert status == 401 and body["error"] == "invalid_client"
    finally:
        tep.close()


def test_connection_body_uses_reference_and_documented_options():
    b = jo.connection_body("workspace")
    assert b["connection_type"] == "JDBC"
    assert b["options"]["client_secret"] == "{{secrets/workspace.microfeatures_day70.loyalty_partner_client_secret}}"
    for k in ("url", "client_id", "token_endpoint", "oauth_scope", "oauth_credential_exchange_method",
              "jdbc_token_parameter_name", "externalOptionsAllowList"):
        assert k in b["options"]
    assert b["environment_settings"]["java_dependencies"] == [jo.DRIVER]
    assert ".example" in b["options"]["url"] and ".example" in b["options"]["token_endpoint"]


class FakeUc:
    """Unity Catalog schemas, secrets and connections endpoints. Like the docs: credential options are not returned by
    GET."""

    def __init__(self, jdbc_allowed=True):
        self.secrets, self.schemas, self.conns, self.calls = {}, set(), {}, []
        self.jdbc_allowed = jdbc_allowed
        self.conns["someone_elses_connection"] = {"name": "someone_elses_connection", "options": {}}
        self.t = 0

    def __call__(self, method, path, body=None):
        u = urllib.parse.urlparse(path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        p = urllib.parse.unquote(u.path)
        self.calls.append((method, p, body))
        if p == "/api/2.1/unity-catalog/current-metastore-assignment":
            return 200, b'{"default_catalog_name": "workspace"}'
        if p == "/api/2.1/unity-catalog/schemas" and method == "POST":
            self.schemas.add(f"{body['catalog_name']}.{body['name']}")
            return 200, b"{}"
        if p.startswith("/api/2.1/unity-catalog/schemas/") and method == "DELETE":
            name = p.rsplit("/", 1)[1]
            for k in [k for k in self.secrets if k.startswith(name + ".")]:
                del self.secrets[k]
            return (200, b"{}") if name in self.schemas and not self.schemas.discard(name) else (404, b"{}")
        if p == jo.SECRETS and method == "POST":
            full = f"{body['catalog_name']}.{body['schema_name']}.{body['name']}"
            assert f"{body['catalog_name']}.{body['schema_name']}" in self.schemas
            self.secrets[full] = body["value"]
            return 200, b"{}"
        if p == jo.SECRETS and method == "GET":
            pre = f"{q['catalog_name']}.{q['schema_name']}."
            return 200, json.dumps({"secrets": [{"name": k.split(".")[-1], "full_name": k}
                                                for k in self.secrets if k.startswith(pre)]}).encode()
        if p.startswith(jo.SECRETS + "/"):
            full = p[len(jo.SECRETS) + 1:]
            if full not in self.secrets:
                return 404, b'{"error_code": "RESOURCE_DOES_NOT_EXIST"}'
            if method == "PATCH":
                self.secrets[full] = body["value"]
            elif method == "DELETE":
                del self.secrets[full]
            return 200, b"{}"
        if p == jo.CONNECTIONS and method == "GET":
            return 200, json.dumps({"connections": [{"name": n} for n in self.conns]}).encode()
        if p == jo.CONNECTIONS and method == "POST":
            if not self.jdbc_allowed:
                return 400, (b'{"error_code": "INVALID_PARAMETER_VALUE", "message": "JDBC connections are not '
                             b'enabled on https://example.invalid workspace 1234567890"}')
            self.t += 1
            self.conns[body["name"]] = {**body, "updated_at": self.t}
            return 200, b"{}"
        if p.startswith(jo.CONNECTIONS + "/"):
            name = p[len(jo.CONNECTIONS) + 1:]
            if name not in self.conns:
                return 404, b'{"error_code": "CONNECTION_DOES_NOT_EXIST"}'
            if method == "GET":
                c = self.conns[name]
                return 200, json.dumps({**c, "options": {k: v for k, v in c["options"].items()
                                                         if k not in ("password", "client_secret")}}).encode()
            if method == "DELETE":
                del self.conns[name]
                return 200, b"{}"
        return 404, b'{"error_code": "ENDPOINT_NOT_FOUND"}'


def _env(monkeypatch, fake):
    monkeypatch.setenv("DATABRICKS_HOST", "https://example.invalid")
    monkeypatch.setenv("DATABRICKS_TOKEN", "test")
    monkeypatch.setattr(jo, "_request", fake)


def test_databricks_run_equals_local_and_cleans_up(monkeypatch, capsys):
    fake = FakeUc()
    _env(monkeypatch, fake)
    assert jo.main(["x", "--databricks"]) == 0
    out = capsys.readouterr().out
    assert "::notice title=Databricks day 70" in out and "example.invalid" not in out
    assert not fake.secrets and not fake.schemas and list(fake.conns) == ["someone_elses_connection"]
    posts = [b for m, p, b in fake.calls if m == "POST" and p == jo.CONNECTIONS]
    values = [b["value"] for m, p, b in fake.calls if p == jo.SECRETS and m in ("POST", "PATCH")]
    assert len(posts) == 1 and posts[0]["options"]["client_secret"].startswith("{{secrets/")
    assert not any(v in json.dumps(posts[0]) for v in values)
    assert not any(m == "PATCH" and p.startswith(jo.CONNECTIONS) for m, p, _ in fake.calls)


def test_jdbc_refused_is_a_redacted_warning_and_cleans_up(monkeypatch, capsys):
    fake = FakeUc(jdbc_allowed=False)
    _env(monkeypatch, fake)
    assert jo.main(["x", "--databricks"]) == 0
    out = capsys.readouterr().out
    assert "::warning title=Databricks day 70" in out
    assert "example.invalid" not in out and "1234567890" not in out
    assert not fake.secrets and not fake.schemas


def test_a_server_that_drops_the_scope_is_reported_not_failed(monkeypatch, capsys):
    """The first cloud run: GET did not echo token_endpoint / oauth_scope. That is reported per option name."""
    fake = FakeUc()
    real = fake.__call__

    def lossy(method, path, body=None):
        s, raw = real(method, path, body)
        if method == "GET" and path.startswith(jo.CONNECTIONS + "/") and s == 200:
            c = json.loads(raw)
            c["options"].pop("oauth_scope", None)
            c["options"]["token_endpoint"] = "<masked>"
            return 200, json.dumps(c).encode()
        return s, raw

    _env(monkeypatch, lossy)
    assert jo.main(["x", "--databricks"]) == 0
    out = capsys.readouterr().out
    assert "oauth_scope=hidden" in out and "token_endpoint=changed" in out and "client_secret=hidden" in out
    assert "loyalty-partner.example" not in out


def test_a_leaking_server_is_an_error(monkeypatch, capsys):
    fake = FakeUc()
    real = fake.__call__

    def leaky(method, path, body=None):
        s, raw = real(method, path, body)
        if method == "GET" and path.startswith(jo.CONNECTIONS + "/") and s == 200:
            c = json.loads(raw)
            c["options"]["leak"] = next(iter(fake.secrets.values()), "")
            return 200, json.dumps(c).encode()
        return s, raw

    _env(monkeypatch, leaky)
    assert jo.main(["x", "--databricks"]) == 1
    assert "::error title=Databricks day 70: differs from local" in capsys.readouterr().out
