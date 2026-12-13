"""Day 68 Databricks: the supplier-credentials scenario passes against the local model of the documented Unity Catalog
secrets rules (150 secrets in one schema, which the old limit of 100 would refuse), result.json is current, and the
REST client sends the documented requests: checked against a fake Unity Catalog server, no credentials."""
import base64
import importlib.util
import json
import urllib.parse

import pytest
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-68-supplier-secrets-vault"
spec = importlib.util.spec_from_file_location("day68_secrets", FEATURE / "secrets_vault.py")
sv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sv)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_is_current_and_headlines():
    local = sv.summarise(sv.scenario(sv.LocalSecrets(), "workspace"))
    assert {k: v for k, v in RESULT.items() if k != "engine"} == local
    assert RESULT["outcomes"] == ["ok"] * 6
    assert RESULT["steps"][0]["past_old_limit"] == 50
    assert RESULT["old_limit"] == {"created": 100, "refused": 50, "stores_fully_covered": 20}


def test_old_limit_refuses_the_scenario():
    store = sv.LocalSecrets(schema_limit=100)
    with pytest.raises(sv.ApiError):          # the 30th store's produce secret was never created
        sv.scenario(store, "workspace")
    assert len(store.items) == 100


class FakeUc:
    """Unity Catalog schemas + secrets endpoints as the docs describe them. Values come back base64-encoded to check
    the client accepts either form."""

    def __init__(self, page=60, available=True):
        self.secrets, self.schemas, self.page, self.available, self.calls = {}, set(), page, available, []

    def __call__(self, method, path, body=None):
        u = urllib.parse.urlparse(path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        p = urllib.parse.unquote(u.path)
        self.calls.append((method, p, dict(q)))
        if p == "/api/2.1/unity-catalog/current-metastore-assignment":
            return 200, b'{"default_catalog_name": "workspace"}'
        if p == "/api/2.1/unity-catalog/schemas" and method == "POST":
            self.schemas.add(f"{body['catalog_name']}.{body['name']}")
            return 200, b"{}"
        if p.startswith("/api/2.1/unity-catalog/schemas/") and method == "DELETE":
            name = p.rsplit("/", 1)[1]
            if any(s.startswith(name + ".") for s in self.secrets):
                return 400, b'{"error_code": "SCHEMA_NOT_EMPTY"}'
            return (200, b"{}") if self.schemas.discard(name) is None else (404, b"{}")
        if not p.startswith(sv.BASE):
            return 404, b'{"error_code": "ENDPOINT_NOT_FOUND"}'
        if not self.available:
            return 404, b'{"error_code": "FEATURE_DISABLED"}'
        if p == sv.BASE and method == "POST":
            full = f"{body['catalog_name']}.{body['schema_name']}.{body['name']}"
            assert f"{body['catalog_name']}.{body['schema_name']}" in self.schemas
            if full in self.secrets:
                return 409, b'{"error_code": "RESOURCE_ALREADY_EXISTS"}'
            self.secrets[full] = {"name": body["name"], "full_name": full, "comment": body["comment"],
                                  "value": body["value"]}
            return 200, json.dumps({"name": body["name"]}).encode()
        if p == sv.BASE and method == "GET":
            assert int(q["page_size"]) == 100
            keys = sorted(k for k in self.secrets if k.startswith(f"{q['catalog_name']}.{q['schema_name']}."))
            start = int(q.get("page_token", 0))
            items = [{k: v for k, v in self.secrets[n].items() if k != "value"} for n in keys[start:start + self.page]]
            out = {"secrets": items}
            if start + self.page < len(keys):
                out["next_page_token"] = str(start + self.page)
            return 200, json.dumps(out).encode()
        full = p[len(sv.BASE) + 1:]
        if full not in self.secrets:
            return 404, b'{"error_code": "RESOURCE_DOES_NOT_EXIST"}'
        if method == "GET":
            item = {k: v for k, v in self.secrets[full].items() if k != "value"}
            if q.get("include_value") == "true":
                item["effective_value"] = base64.b64encode(self.secrets[full]["value"].encode()).decode()
            return 200, json.dumps(item).encode()
        if method == "PATCH":
            assert q.get("update_mask") == "*"
            self.secrets[full]["value"] = body["value"]
            return 200, b"{}"
        if method == "DELETE":
            del self.secrets[full]
            return 200, b"{}"
        return 405, b"{}"


def _env(monkeypatch, fake):
    monkeypatch.setenv("DATABRICKS_HOST", "https://example.invalid")
    monkeypatch.setenv("DATABRICKS_TOKEN", "test")
    monkeypatch.setattr(sv, "_request", fake)


def test_databricks_run_equals_local_and_cleans_up(monkeypatch, capsys):
    fake = FakeUc()
    _env(monkeypatch, fake)
    assert sv.main(["x", "--databricks"]) == 0
    out = capsys.readouterr().out
    assert "::notice title=Databricks day 68" in out and "150 secrets" in out and "example.invalid" not in out
    assert not fake.secrets and not fake.schemas
    assert sum(1 for m, p, _ in fake.calls if m == "PATCH") == 30


def test_feature_off_is_a_warning(monkeypatch, capsys):
    fake = FakeUc(available=False)
    _env(monkeypatch, fake)
    assert sv.main(["x", "--databricks"]) == 0
    assert "::warning title=Databricks day 68" in capsys.readouterr().out
    assert not fake.schemas


def test_cloud_mismatch_is_an_error(monkeypatch, capsys):
    fake = FakeUc()
    real_delete = sv.UcSecrets.delete
    monkeypatch.setattr(sv.UcSecrets, "delete", lambda self, n: None if n.endswith("s01_bakery") else real_delete(self, n))
    _env(monkeypatch, fake)
    assert sv.main(["x", "--databricks"]) == 1
    assert "::error title=Databricks day 68: differs from local" in capsys.readouterr().out
