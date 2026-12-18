"""Day 74 Google Cloud: the data lineage remote MCP server answers where a recipe change flowed. The local walks are
right, result.json is current, and the cloud flow (custom lineage via REST, then tools/list, search_lineage and
list_runs over JSON-RPC) passes against a fake server, fails on a wrong answer, falls back to an initialize handshake,
and parses SSE replies and snake_case schemas. No credentials."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-74-allergen-lineage-mcp"
spec = importlib.util.spec_from_file_location("allergen74", FEATURE / "allergen_lineage_mcp.py")
am = importlib.util.module_from_spec(spec)
spec.loader.exec_module(am)


def test_result_is_current():
    assert json.loads((FEATURE / "result.json").read_text()) == json.loads(json.dumps(am.summarise(am.plan())))


def test_walks():
    p = am.plan()
    assert len(p["both"]) == 7 and max(x["depth"] for x in p["both"]) == 3
    assert {x["target"] for x in p["both"]} == {"recipe_master", "nutrition_facts", "shelf_labels", "online_catalog",
                                                "allergen_filter_index"}
    assert "price_book" not in {x["target"] for x in p["both"]}
    assert {x["target"] for x in p["central"]} == {"recipe_master", "nutrition_facts", "shelf_labels"}
    assert "cmf-d74 produce price sync" not in p["processes"]


def test_helpers():
    assert am.adapt({"rootCriteria": {"maxDepth": 1}}, {"root_criteria": {"properties": {"max_depth": {}}}}) == \
        {"root_criteria": {"max_depth": 1}}
    assert am.adapt({"rootCriteria": 1}, {"rootCriteria": {}}) == {"rootCriteria": 1}
    sse = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n\n'
    assert am.jsonrpc_body(sse, "text/event-stream") == {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}
    assert am.tool_payload({"content": [{"type": "text", "text": '{"links": []}'}]}) == {"links": []}
    assert am.tool_payload({"structuredContent": {"a": 1}, "content": []}) == {"a": 1}


class FakeServer:
    """Data Lineage REST (processes, runs, events, LRO deletes) + the MCP endpoint."""

    def __init__(self, project, snake_schema=False, sse=False, stateless=True, wrong=False):
        self.project, self.snake, self.sse, self.stateless, self.wrong = project, snake_schema, sse, stateless, wrong
        self.processes, self.runs, self.links, self.n, self.calls = {}, {}, [], 0, []

    def __call__(self, method, url, body=None, headers=None):
        headers = headers or {}
        self.calls.append((method, url.split("?")[0], headers.get("Mcp-Method")))
        body = json.loads(body) if body else None
        if url == am.MCP:
            return self.mcp(body, headers)
        path = url.split("/v1/", 1)[1].split("?")[0]
        if method == "GET" and path.endswith("/processes"):
            loc = path.split("/locations/")[1].split("/")[0]
            return 200, {}, json.dumps({"processes": [{"name": k, "displayName": v["displayName"]}
                                                      for k, v in self.processes.items() if v["loc"] == loc]}).encode()
        if method == "DELETE":
            name = path
            self.processes.pop(name, None)
            self.links = [x for x in self.links if x["process"] != name]
            self.runs = {k: v for k, v in self.runs.items() if not k.startswith(name)}
            return 200, {}, json.dumps({"name": "projects/p/locations/us/operations/x", "done": True}).encode()
        if method == "POST" and path.endswith("/processes"):
            self.n += 1
            loc = path.split("/locations/")[1].split("/")[0]
            name = f"{path}/p{self.n}"
            self.processes[name] = {"displayName": body["displayName"], "loc": loc}
            return 200, {}, json.dumps({"name": name}).encode()
        if method == "POST" and path.endswith("/runs"):
            self.n += 1
            name = f"{path}/r{self.n}"
            self.runs[name] = body
            return 200, {}, json.dumps({"name": name}).encode()
        if method == "POST" and path.endswith("/lineageEvents"):
            proc = path.split("/runs/")[0]
            for lk in body["links"]:
                self.links.append({"process": proc, "loc": self.processes[proc]["loc"],
                                   "s": lk["source"]["fullyQualifiedName"], "t": lk["target"]["fullyQualifiedName"]})
            return 200, {}, b"{}"
        return 404, {}, b'{"error": {"message": "not found"}}'

    def reply(self, rid, result):
        msg = json.dumps({"jsonrpc": "2.0", "id": rid, "result": result})
        if self.sse:
            return 200, {"content-type": "text/event-stream"}, f"event: message\ndata: {msg}\n\n".encode()
        return 200, {"content-type": "application/json"}, msg.encode()

    def mcp(self, body, headers):
        m = body["method"]
        if not self.stateless and m not in ("initialize",) and "Mcp-Session-Id" not in headers:
            return 400, {}, b'{"error": {"message": "missing session"}}'
        if m == "initialize":
            return 200, {"content-type": "application/json", "mcp-session-id": "s1"}, json.dumps(
                {"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": am.LEGACY_PROTOCOL}}).encode()
        if m == "notifications/initialized":
            return 202, {}, b""
        if m == "tools/list":
            props = {"parent": {}, "locations": {}, "rootCriteria": {"properties": {}}, "direction": {},
                     "limits": {"properties": {"maxDepth": {}, "maxResults": {}}}}
            if self.snake:
                props = {"parent": {}, "locations": {}, "root_criteria": {"properties": {}}, "direction": {},
                         "limits": {"properties": {"max_depth": {}, "max_results": {}}}}
            return self.reply(body["id"], {"tools": [{"name": "search_lineage", "inputSchema": {"properties": props}},
                                                     {"name": "list_runs",
                                                      "inputSchema": {"properties": {"parent": {}}}}]})
        assert headers.get("Authorization") is None and headers.get("auth") == "yes"
        args = body["params"]["arguments"]
        if body["params"]["name"] == "list_runs":
            proc = args["parent"]
            if self.processes[proc]["loc"] != "global" and headers.get("Mcp-Param-Region") is None:
                return self.reply(body["id"], {"isError": True, "content": [
                    {"type": "text", "text": "Location us-central1 needs to be \"global\""}]})
            runs = [{"name": k} for k in self.runs if k.startswith(proc + "/")]
            return self.reply(body["id"], {"content": [{"type": "text", "text": json.dumps({"runs": runs})}]})
        loc = args["parent"].rsplit("/", 1)[-1]
        if loc not in args["locations"]:  # what the real server answered on 2026-12-17
            return self.reply(body["id"], {"isError": True, "content": [{"type": "text", "text": json.dumps(
                {"error": {"code": 400, "message": f"Location {loc} needs to be in the list of locations"}})}]})
        rc = args.get("root_criteria") or args["rootCriteria"]
        root = rc["entities"]["entities"][0]["fullyQualifiedName"]
        links = [x for x in self.links if x["loc"] in args["locations"]]
        out, frontier, depth = [], {root}, 0
        while frontier and depth < 10:
            depth += 1
            nxt = set()
            for x in links:
                if x["s"] in frontier and not any(o["source"]["fullyQualifiedName"] == x["s"] and
                                                  o["target"]["fullyQualifiedName"] == x["t"] for o in out):
                    out.append({"source": {"fullyQualifiedName": x["s"]}, "target": {"fullyQualifiedName": x["t"]},
                                "depth": str(depth), "location": f"projects/p/locations/{x['loc']}",
                                "processes": [{"process": {"name": x["process"],
                                                           "displayName": self.processes[x["process"]][
                                                               "displayName"]}}]})
                    nxt.add(x["t"])
            frontier = nxt
        if self.wrong:
            out = out[:-1]
        return self.reply(body["id"], {"content": [{"type": "text", "text": json.dumps({"links": out})}]})


def _run(capsys, **kw):
    fake = FakeServer("proj-x", **kw)
    rc = am.run_cloud(am.Cloud("proj-x", transport=fake, sleep=lambda s: None), wait_s=0)
    return rc, capsys.readouterr().out, fake


def test_cloud_flow(capsys):
    rc, out, fake = _run(capsys)
    assert rc == 0, out
    assert "5 tables to re-check" in out and "1 run = local" in out and "refused without Mcp-Param-Region" in out
    assert "= local)" in out  # process display names from the field mask
    assert fake.processes == {} and "proj-x" not in out


def test_cloud_snake_sse_and_legacy_handshake(capsys):
    rc, out, fake = _run(capsys, snake_schema=True, sse=True, stateless=False)
    assert rc == 0, out
    assert any(c[2] is None and c[0] == "POST" and c[1] == am.MCP for c in fake.calls)


def test_cloud_wrong_answer_fails(capsys):
    rc, out, fake = _run(capsys, wrong=True)
    assert rc == 1 and "differs from local" in out and fake.processes == {}
