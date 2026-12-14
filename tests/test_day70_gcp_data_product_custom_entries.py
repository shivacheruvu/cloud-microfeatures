"""Day 70 Google Cloud: the grocery-feeds data product plan follows the documented rules (custom entry groups only,
same region, ID pattern, <= 10 assets per add), result.json is current, and the cloud run creates, checks and deletes
everything: checked against a fake Dataplex API, no credentials."""
import importlib.util
import json
import urllib.parse
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-70-grocery-feeds-data-product"
spec = importlib.util.spec_from_file_location("day70_dp", FEATURE / "data_product.py")
dp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dp)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_is_current_and_headlines():
    assert RESULT == dp.summarise(dp.plan())
    assert RESULT["entries"] == RESULT["assets"] == 4 and RESULT["bigquery_assets"] == 0
    assert [r["why"] for r in RESULT["rejected"]] == ["system entry group", "different region"]


def test_rules():
    assert dp.check_candidate({"resource_group": "@bigquery", "location": "us-central1", "id": "a"},
                              "us-central1") == "system entry group"
    assert dp.check_candidate({"resource_group": "g", "location": "us", "id": "a"}, "us-central1") == "different region"
    assert dp.check_candidate({"resource_group": "g", "location": "us-central1", "id": "Bad_ID"},
                              "us-central1") == "invalid id"
    assert dp.ID_RE.match(dp.PRODUCT) and not dp.ID_RE.match("-x") and not dp.ID_RE.match("x-")
    assert dp.asset_resource("p", "us-central1", "e") == \
        "//dataplex.googleapis.com/projects/p/locations/us-central1/entryGroups/cmf-d70-grocery-feeds/entries/e"


class FakeDataplex:
    """Entry types, entry groups, entries, data products and data assets, with long-running operations that finish
    on the first poll. `number_only` makes asset creation accept only the project-number form."""

    def __init__(self, number_only=False, drop_asset=False, throttle_every=0):
        self.objs, self.calls, self.ops = {}, [], 0
        self.number_only, self.drop_asset, self.throttle_every = number_only, drop_asset, throttle_every

    def _op(self, response):
        self.ops += 1
        name = f"projects/p/locations/us-central1/operations/op{self.ops}"
        self.objs[name] = {"name": name, "done": True, "response": response}
        return 200, json.dumps({"name": name, "done": False}).encode()

    def __call__(self, method, url, body=None):
        u = urllib.parse.urlparse(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        path = u.path.removeprefix("/v1/")
        b = json.loads(body) if body else None
        self.calls.append((method, path, q, b))
        if self.throttle_every and len(self.calls) % self.throttle_every == 0:  # the per-minute quota
            return 429, b'{"error": {"message": "Quota exceeded"}}'
        if "/operations/" in path:
            return 200, json.dumps(self.objs[path]).encode()
        if method == "POST":
            idkey = next(k for k in q if k.lower().replace("_", "").endswith("id"))
            name = f"{path}/{q[idkey]}"
            if name in self.objs:
                return 409, b'{"error": {"message": "already exists"}}'
            if path.endswith("/dataAssets"):
                if self.number_only and "/projects/123456789/" not in b["resource"]:
                    return 400, b'{"error": {"message": "invalid resource"}}'
                if not b["resource"].startswith("//dataplex.googleapis.com/") or "/entryGroups/" not in b["resource"]:
                    return 400, b'{"error": {"message": "invalid resource"}}'
                entry = "projects/p/" + b["resource"].split("/projects/", 1)[1].split("/", 1)[1]
                if entry not in self.objs:
                    return 400, b'{"error": {"message": "entry not found"}}'
            if "/entries" in path:
                assert b["entryType"].endswith(f"/entryTypes/{dp.ENTRY_TYPE}") and b["entrySource"]["system"]
                self.objs[name] = {"name": name, **b}
                return 200, json.dumps(self.objs[name]).encode()
            if path.endswith("/dataProducts"):
                assert b["ownerEmails"] and b["displayName"]
            self.objs[name] = {"name": name, **b}
            if path.endswith("/entryGroups"):  # the service gives the group its own catalog entry
                ge = f"{name}/entries/{q[idkey]}_entry"
                self.objs[ge] = {"name": ge}
            return self._op(self.objs[name])
        if method == "GET":
            kids = [v for k, v in sorted(self.objs.items())
                    if k.startswith(path + "/") and k.count("/") == path.count("/") + 1]
            parent = path.rsplit("/", 1)[0]
            if parent not in self.objs and not path.endswith("/entries") and path.endswith("/dataAssets"):
                return 404, b'{"error": {"message": "not found"}}'
            key = "dataAssets" if path.endswith("/dataAssets") else "entries"
            if key == "dataAssets" and self.drop_asset:
                kids = kids[1:]
            return 200, json.dumps({key: kids}).encode()
        if method == "DELETE":
            if path not in self.objs:
                return 404, b'{"error": {"message": "not found"}}'
            if path.endswith(f"/entryGroups/{dp.ENTRY_GROUP}"):
                self.objs.pop(f"{path}/entries/{dp.GROUP_ENTRY}", None)  # deleted with its group
            if any(k.startswith(path + "/") for k in self.objs if "/operations/" not in k):
                return 400, b'{"error": {"message": "has children"}}'
            del self.objs[path]
            return self._op({})
        return 405, b"{}"


def _run(fake, number=None):
    return dp.run_cloud(dp.Dataplex("p", "us-central1", transport=fake, sleep=lambda s: None), "owner@example.com", number)


def _left(fake):
    return [k for k in fake.objs if "/operations/" not in k]


def test_cloud_run_equals_plan_and_cleans_up(capsys):
    fake = FakeDataplex()
    assert _run(fake) == 0
    out = capsys.readouterr().out
    assert f"::notice title={dp.TITLE}" in out and "4 custom entries" in out and "project id form" in out
    assert "owner@example.com" not in out and "group's own entry is listed too" in out
    assert _left(fake) == []
    assets = [c for c in fake.calls if c[0] == "POST" and c[1].endswith("/dataAssets")]
    assert len(assets) == 4


def test_project_number_form_fallback(capsys):
    fake = FakeDataplex(number_only=True)
    assert _run(fake, "123456789") == 0
    out = capsys.readouterr().out
    assert "project number form" in out and "123456789" not in out
    assert _left(fake) == []


def test_missing_asset_is_an_error_and_still_cleans_up(capsys):
    fake = FakeDataplex(drop_asset=True)
    assert _run(fake) == 1
    assert f"::error title={dp.TITLE} differs from the plan" in capsys.readouterr().out
    assert _left(fake) == []


def test_quota_429_is_retried(capsys):
    fake = FakeDataplex(throttle_every=7)
    d = dp.Dataplex("p", "us-central1", transport=fake, sleep=lambda s: None)
    assert dp.run_cloud(d, "owner@example.com") == 0
    out = capsys.readouterr().out
    assert d.retries > 0 and "quota retries" in out and "warning" not in out
    assert _left(fake) == []
