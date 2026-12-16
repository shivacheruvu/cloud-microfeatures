"""Day 72 Google Cloud: a custom directed entry link type (feeds-into) in Knowledge Catalog. The plan follows the
documented rules, result.json is current, and the REST client creates the link type and links with the documented
bodies, compares what it reads back and deletes everything: checked against a fake Dataplex server, no credentials."""
import importlib.util
import json
import urllib.parse
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-72-feed-links"
spec = importlib.util.spec_from_file_location("day72_links", FEATURE / "feed_links.py")
fl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fl)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_is_current_and_headlines():
    assert RESULT == fl.summarise(fl.plan())
    assert RESULT["entries"] == 6 and len(RESULT["links"]) == 4
    assert RESULT["upstream"]["margin-report"] == ["off-daily-delta", "supplier-price-book"]  # two hops
    assert RESULT["upstream"]["replenishment-orders"] == ["anteater-scan-export", "store-planogram"]
    assert {r["why"] for r in RESULT["refused_by_rules"]} == {"source type not allowed",
                                                              "an entry can't link to itself"}


def test_upstream_walk_handles_cycles():
    assert fl.upstream([("a", "b"), ("b", "a"), ("c", "a")], "a") == ["a", "b", "c"]


class FakeDataplex:
    """Entry types, entry groups, entries, entry link types and entry links. Enforces the documented rules: a
    directed link lives in the source entry's group, can't reference one entry twice, and its source must be of an
    allowed type; deleting a link type deletes its links. Creates and deletes of types/groups are long-running."""

    def __init__(self, project):
        self.p = project
        self.objs = {}
        self.calls = []
        # a leftover link from an interrupted run
        self.objs[f"projects/{project}/locations/us-central1/entryGroups/{fl.GROUP}/entryLinks/off-to-price-book"] = {}

    def op(self, done_resp):
        return 200, json.dumps({"name": "projects/x/locations/us-central1/operations/op1", "done": True,
                                "response": done_resp}).encode()

    def __call__(self, method, url, body=None):
        u = urllib.parse.urlparse(url)
        path = u.path.removeprefix("/v1/")
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        b = json.loads(body) if body else None
        self.calls.append((method, path, b))
        if method == "POST":
            rid = next(v for k, v in q.items() if k.endswith("Id"))
            name = f"{path}/{rid}"
            if name in self.objs:
                return 409, b'{"error": {"message": "exists"}}'
            if path.endswith("/entryLinks"):
                refs = b["entryReferences"]
                src = next(r["name"] for r in refs if r["type"] == "SOURCE")
                dst = next(r["name"] for r in refs if r["type"] == "TARGET")
                if src == dst:
                    return 400, b'{"error": {"message": "same entry"}}'
                if not src.startswith(path.removesuffix("/entryLinks") + "/entries/"):
                    return 400, b'{"error": {"message": "ENTRY_LINK_NOT_ALLOWED_IN_ENTRY_GROUP_ERROR"}}'
                lt = self.objs[b["entryLinkType"]]
                allowed = lt["directed"]["source"]["allowedTypes"]["names"]
                if self.objs[src]["entryType"] not in allowed:
                    return 400, b'{"error": {"message": "source entry type not allowed"}}'
                for r in refs:
                    assert r["name"] in self.objs
                self.objs[name] = {**b, "name": name}
                return 200, json.dumps(self.objs[name]).encode()
            self.objs[name] = {**(b or {}), "name": name}
            if path.endswith("/entries"):
                return 200, json.dumps(self.objs[name]).encode()
            return self.op(self.objs[name])
        if method == "GET":
            if path in self.objs:
                return 200, json.dumps(self.objs[path]).encode()
            return 404, b'{"error": {"message": "not found"}}'
        if method == "DELETE":
            if path not in self.objs:
                return 404, b'{"error": {"message": "not found"}}'
            del self.objs[path]
            if "/entryLinkTypes/" in path:
                for k in [k for k, v in self.objs.items() if v.get("entryLinkType") == path]:
                    del self.objs[k]
            if path.endswith("/entries/" + path.rsplit("/", 1)[-1]):
                return 200, b"{}"
            return self.op({})
        raise AssertionError((method, url))


def test_cloud_flow_against_fake(capsys):
    fake = FakeDataplex("proj-x")
    dp = fl.Dataplex("proj-x", "us-central1", transport=fake, sleep=lambda s: None)
    assert fl.run_cloud(dp) == 0
    out = capsys.readouterr().out
    assert "differs" not in out and "::error" not in out
    assert "upstream of margin-report = off-daily-delta, supplier-price-book" in out
    assert "margin-to-replenishment: refused 400" in out and "price-book-to-itself: refused 400" in out
    assert "0 of 4 links still readable" in out
    assert fake.objs == {}  # everything deleted, the leftover too
    lt = next(b for m, p, b in fake.calls if m == "POST" and p.endswith("/entryLinkTypes"))
    assert lt["directed"]["source"]["allowedTypes"]["names"] == [
        f"projects/proj-x/locations/us-central1/entryTypes/{fl.FEED_TYPE}"]
    assert lt["directed"]["target"] == {"allowAllTypes": True}
    assert "proj-x" not in out


def test_cloud_reports_a_difference(capsys):
    fake = FakeDataplex("proj-x")
    dp = fl.Dataplex("proj-x", "us-central1", transport=fake, sleep=lambda s: None)
    real = dp.get_link

    def swapped(lid):
        got = real(lid)
        if lid == "price-book-to-margin":
            got["entryReferences"] = list(reversed([{**r, "type": t} for r, t in
                                                    zip(got["entryReferences"], ["TARGET", "SOURCE"])]))
        return got

    dp.get_link = swapped
    assert fl.run_cloud(dp) == 1
    assert "differs from the plan" in capsys.readouterr().out
    assert fake.objs == {}
