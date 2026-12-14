"""Day 69 Databricks: supplier connections reference Unity Catalog secrets. The scenario passes against the local model
of the documented rules, result.json is current, the connections are created with the documented
{{secrets/<catalog>.<schema>.<secret>}} reference (never the value), and the REST client cleans up: checked against a
fake Unity Catalog server, no credentials."""
import importlib.util
import json
import urllib.parse
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-69-supplier-connections-secret-refs"
spec = importlib.util.spec_from_file_location("day69_conns", FEATURE / "supplier_connections.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_is_current_and_headlines():
    local = sc.summarise(sc.scenario(sc.LocalUc(), "workspace"))
    assert {k: v for k, v in RESULT.items() if k != "engine"} == local
    assert RESULT["outcomes"] == ["ok"] * 5
    assert RESULT["connection_types"] == ["HTTP", "MYSQL", "POSTGRESQL"]
    assert RESULT["local_resolution"]["resolves_to_current_value"] is True


def test_reference_form():
    assert sc.ref("workspace", "x") == "{{secrets/workspace.microfeatures_day69.x}}"


def test_a_plaintext_connection_would_leak_and_need_updates():
    uc = sc.LocalUc()
    uc.SENSITIVE = set()  # as if the option were not masked: the value would sit in the connection's metadata
    uc.create_connection("c", "POSTGRESQL", {"password": "plain-value"}, "")
    assert "plain-value" in json.dumps(uc.get_connection("c"))


class FakeUc:
    """Unity Catalog schemas, secrets and connections endpoints. Like the docs: credential options are not returned by
    GET; connection references stay references."""

    def __init__(self, connections_allowed=True):
        self.secrets, self.schemas, self.conns, self.calls = {}, set(), {}, []
        self.connections_allowed = connections_allowed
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
                del self.secrets[k]  # force=true
            return (200, b"{}") if name in self.schemas and not self.schemas.discard(name) else (404, b"{}")
        if p == sc.SECRETS and method == "POST":
            full = f"{body['catalog_name']}.{body['schema_name']}.{body['name']}"
            assert f"{body['catalog_name']}.{body['schema_name']}" in self.schemas
            if full in self.secrets:
                return 409, b'{"error_code": "RESOURCE_ALREADY_EXISTS"}'
            self.secrets[full] = body["value"]
            return 200, b"{}"
        if p == sc.SECRETS and method == "GET":
            pre = f"{q['catalog_name']}.{q['schema_name']}."
            return 200, json.dumps({"secrets": [{"name": k.split(".")[-1], "full_name": k}
                                                for k in self.secrets if k.startswith(pre)]}).encode()
        if p.startswith(sc.SECRETS + "/"):
            full = p[len(sc.SECRETS) + 1:]
            if full not in self.secrets:
                return 404, b'{"error_code": "RESOURCE_DOES_NOT_EXIST"}'
            if method == "PATCH":
                self.secrets[full] = body["value"]
            elif method == "DELETE":
                del self.secrets[full]
            return 200, b"{}"
        if p == sc.CONNECTIONS and method == "GET":
            return 200, json.dumps({"connections": [{"name": n} for n in self.conns]}).encode()
        if p == sc.CONNECTIONS and method == "POST":
            if not self.connections_allowed:
                return 403, b'{"error_code": "PERMISSION_DENIED"}'
            if body["name"] in self.conns:
                return 409, b'{"error_code": "CONNECTION_ALREADY_EXISTS"}'
            self.t += 1
            self.conns[body["name"]] = {**body, "updated_at": self.t}
            return 200, b"{}"
        if p.startswith(sc.CONNECTIONS + "/"):
            name = p[len(sc.CONNECTIONS) + 1:]
            if name not in self.conns:
                return 404, b'{"error_code": "CONNECTION_DOES_NOT_EXIST"}'
            if method == "GET":
                c = self.conns[name]
                return 200, json.dumps({**c, "options": {k: v for k, v in c["options"].items()
                                                         if k not in ("password", "bearer_token")}}).encode()
            if method == "DELETE":
                del self.conns[name]
                return 200, b"{}"
        return 404, b'{"error_code": "ENDPOINT_NOT_FOUND"}'


def _env(monkeypatch, fake):
    monkeypatch.setenv("DATABRICKS_HOST", "https://example.invalid")
    monkeypatch.setenv("DATABRICKS_TOKEN", "test")
    monkeypatch.setattr(sc, "_request", fake)


def test_databricks_run_equals_local_and_cleans_up(monkeypatch, capsys):
    fake = FakeUc()
    _env(monkeypatch, fake)
    assert sc.main(["x", "--databricks"]) == 0
    out = capsys.readouterr().out
    assert "::notice title=Databricks day 69" in out and "example.invalid" not in out
    assert not fake.secrets and not fake.schemas and list(fake.conns) == ["someone_elses_connection"]
    posts = [b for m, p, b in fake.calls if m == "POST" and p == sc.CONNECTIONS]
    assert len(posts) == 3
    secret_values = [b["value"] for m, p, b in fake.calls if p == sc.SECRETS and m == "POST"]
    for b in posts:  # every credential option is a reference, never a value
        cred = b["options"].get("password") or b["options"].get("bearer_token")
        assert cred.startswith("{{secrets/workspace.microfeatures_day69.") and cred.endswith("}}")
        assert not any(v in json.dumps(b) for v in secret_values)
    assert not any(m == "PATCH" and p.startswith(sc.CONNECTIONS) for m, p, _ in fake.calls)


def test_connections_refused_is_a_warning_and_cleans_up(monkeypatch, capsys):
    fake = FakeUc(connections_allowed=False)
    _env(monkeypatch, fake)
    assert sc.main(["x", "--databricks"]) == 0
    assert "::warning title=Databricks day 69" in capsys.readouterr().out
    assert not fake.secrets and not fake.schemas


def test_a_leaking_server_is_an_error(monkeypatch, capsys):
    fake = FakeUc()
    real = fake.__call__

    def leaky(method, path, body=None):  # a server that echoes credential options back
        s, raw = real(method, path, body)
        if method == "GET" and path.startswith(sc.CONNECTIONS + "/") and s == 200:
            name = urllib.parse.unquote(path[len(sc.CONNECTIONS) + 1:])
            c = dict(fake.conns[name])
            c["options"] = {**c["options"], "leak": next(iter(fake.secrets.values()), "")}
            return 200, json.dumps(c).encode()
        return s, raw

    _env(monkeypatch, leaky)
    assert sc.main(["x", "--databricks"]) == 1
    assert "::error title=Databricks day 69: differs from local" in capsys.readouterr().out
