"""Day 73 Google Cloud: multi-region lineage search for a supplier-lot recall. The local breadth-first walks are right,
result.json is current, and the cloud flow (custom lineage written per location, searchLineageStreaming over the listed
locations, cleanup) passes against a fake Data Lineage server, fails on a wrong search result, and parses streamed
chunks. No credentials."""
import importlib.util
import json
import re
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-73-recall-lineage-search"
spec = importlib.util.spec_from_file_location("recall73", FEATURE / "recall_lineage.py")
rl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rl)


def test_result_is_current():
    saved = json.loads((FEATURE / "result.json").read_text())
    assert saved == json.loads(json.dumps(rl.summarise(rl.plan())))


def test_walks():
    p = rl.plan()
    full = p["recall downstream, all locations"]
    assert len(full["links"]) == 8 and full["max_depth"] == 4 and full["link_locations"] == ["us", "us-central1",
                                                                                              "us-east1"]
    assert "bakery_production" not in full["entities"] and "recall_notice_list" in full["entities"]
    one = p["recall downstream, us-central1 only"]
    assert one["entities"] == ["dc_central_receipts", "store_stock_chi"]
    up = p["NYC sales upstream, all locations"]
    assert [(x["source"], x["depth"]) for x in up["links"]] == [("store_stock_nyc", 1), ("dc_east_receipts", 2),
                                                                ("supplier_lot_feed", 3)]


def test_stream_chunks():
    a = b'[{"links": [{"depth": 1}]},\n{"links": [], "unreachable": ["projects/1/locations/eu"]}]'
    assert len(rl.stream_chunks(a)) == 2
    b = b'{"links": [{"depth": 1}]}\n{"links": []}'
    assert len(rl.stream_chunks(b)) == 2
    assert rl.stream_chunks(b"") == []


class FakeLineage:
    """Processes / runs / lineageEvents per location, LRO deletes, and searchLineageStreaming as a BFS over the
    locations listed in the request."""

    def __init__(self, project, drop_location=None):
        self.project, self.drop = project, drop_location
        self.processes, self.runs, self.events, self.n = {}, {}, [], 0
        self.calls = []

    def __call__(self, method, url, body=None):
        self.calls.append((method, url))
        body = json.loads(body) if body else None
        path = url.split("/v1/", 1)[1]
        if method == "POST" and path.endswith(":searchLineageStreaming"):
            assert body["parent"] == path.split(":")[0]
            loc = body["parent"].rsplit("/", 1)[-1]
            if loc not in body["locations"]:  # what the real API answered on 2026-12-16
                return 400, json.dumps({"error": {"message": f"Location {loc} needs to be in the list of locations "
                                                             f"{body['locations']}."}}).encode()
            return 200, self.search(body)
        m = re.fullmatch(r"projects/[^/]+/locations/([^/]+)/processes(\?.*)?", path)
        if m and method == "GET":
            return 200, json.dumps({"processes": [p for n, p in self.processes.items()
                                                  if f"/locations/{m.group(1)}/" in n]}).encode()
        if m and method == "POST":
            self.n += 1
            name = f"projects/{self.project}/locations/{m.group(1)}/processes/p{self.n}"
            self.processes[name] = {"name": name, "displayName": body["displayName"]}
            return 200, json.dumps(self.processes[name]).encode()
        if method == "POST" and path.endswith("/runs"):
            assert body["state"] == "COMPLETED" and body["startTime"]
            self.n += 1
            name = f"{path[:-5]}/runs/r{self.n}"
            self.runs[name] = path[:-5]
            return 200, json.dumps({"name": name}).encode()
        if method == "POST" and path.endswith("/lineageEvents"):
            run = path[:-len("/lineageEvents")]
            loc = run.split("/locations/")[1].split("/")[0]
            for lk in body["links"]:
                self.events.append((self.runs[run], loc, lk["source"]["fullyQualifiedName"],
                                    lk["target"]["fullyQualifiedName"]))
            return 200, b"{}"
        if method == "DELETE" and "/processes/" in path:
            name = path.split("?")[0]
            self.processes.pop(name, None)
            self.events = [e for e in self.events if e[0] != name]
            return 200, json.dumps({"name": name.split("/processes/")[0] + "/operations/o1", "done": True}).encode()
        return 404, b'{"error": {"message": "not found"}}'

    def search(self, body):
        root = body["rootCriteria"]["entities"]["entities"][0]["fullyQualifiedName"]
        down = body["direction"] == "DOWNSTREAM"
        links = [e for e in self.events if e[1] in body["locations"] and e[1] != self.drop]
        out, frontier, seen = [], {root}, {root}
        for depth in range(1, body["limits"]["maxDepth"] + 1):
            nxt = set()
            for _, loc, s, t in links:
                near, far = (s, t) if down else (t, s)
                if near in frontier:
                    out.append({"source": {"fullyQualifiedName": s}, "target": {"fullyQualifiedName": t},
                                "depth": depth, "location": f"projects/123456789/locations/{loc}"})
                    if far not in seen:
                        seen.add(far)
                        nxt.add(far)
            frontier = nxt
        chunks = [{"links": out[:3]}, {"links": out[3:], "unreachable": []}]
        return json.dumps(chunks).encode()


def test_cloud_flow_passes_and_cleans_up(capsys):
    fake = FakeLineage("proj-x")
    lin = rl.Lineage("proj-x", transport=fake, sleep=lambda s: None)
    assert rl.run_cloud(lin, wait_s=0) == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "8 links" in out and "us-central1 alone: 2 links" in out and "= local" in out
    assert "proj-x" not in out and "123456789" not in out
    assert not fake.processes and not fake.events          # everything deleted
    assert any(u.endswith("/locations/us:searchLineageStreaming") for _, u in fake.calls)
    assert any(u.endswith("/locations/us-central1:searchLineageStreaming") for _, u in fake.calls)
    assert any("/locations/us-east1/processes" in u for _, u in fake.calls)


def test_cloud_flow_fails_when_a_location_is_missing(capsys):
    fake = FakeLineage("proj-x", drop_location="us-east1")
    lin = rl.Lineage("proj-x", transport=fake, sleep=lambda s: None)
    assert rl.run_cloud(lin, wait_s=0) == 1
    out = capsys.readouterr().out
    assert "::error" in out and "differs from local" in out and not fake.processes


def test_cloud_api_error_is_reported(capsys):
    def boom(method, url, body=None):
        return 403, b'{"error": {"message": "Permission datalineage.processes.list denied on proj-x"}}'
    lin = rl.Lineage("proj-x", transport=boom, sleep=lambda s: None)
    assert rl.run_cloud(lin, wait_s=0) == 1
    out = capsys.readouterr().out
    assert "::error" in out and "proj-x" not in out and "<project>" in out


def test_waits_for_a_freshly_enabled_api(capsys):
    fake = FakeLineage("proj-x")
    state = {"n": 0}

    def slow_start(method, url, body=None):
        state["n"] += 1
        if state["n"] <= 2:
            return 403, (b'{"error": {"message": "Data Lineage API has not been used in project proj-x before or it '
                         b'is disabled."}}')
        return fake(method, url, body)
    slept = []
    lin = rl.Lineage("proj-x", transport=slow_start, sleep=slept.append)
    assert rl.run_cloud(lin, wait_s=0) == 0
    assert slept.count(30) == 2 and "::notice" in capsys.readouterr().out and not fake.processes
