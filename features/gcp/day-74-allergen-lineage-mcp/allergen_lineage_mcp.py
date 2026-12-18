"""Day 74 (Google Cloud): ask the **data lineage remote MCP server** where a recipe change flowed (Knowledge Catalog,
GA in the Google Cloud release notes on 2026-12-17).

  python allergen_lineage_mcp.py          # local: the lineage graph and the answers the MCP tools should give;
                                          # writes result.json
  python allergen_lineage_mcp.py --cloud  # write the same custom lineage with the Data Lineage API, then ask the
                                          # remote MCP server (https://datalineage.googleapis.com/mcp) with plain
                                          # JSON-RPC: tools/list, search_lineage, list_runs; require local answers

The bakery supplier adds sesame to the brioche bun. The spec change lands in `supplier_spec_feed`; which tables must be
re-checked before the allergen labels are right? Lineage lives where each process ran: the recipe sync and shelf-label
print in us-central1, the online catalog in the us multi-region. An agent connected to the lineage MCP server answers
with one `search_lineage` call over both locations, the same graph walk the local model does.

Every entity is a BigQuery-style name in dataset `cmf_d74_allergen`; the lineage events are written by hand (custom
lineage), so no table has to exist and no query runs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Google Cloud day 74"
API = "https://datalineage.googleapis.com/v1"
MCP = "https://datalineage.googleapis.com/mcp"
PROTOCOL = "2026-07-28"  # stateless MCP: no initialize handshake, no session id
LEGACY_PROTOCOL = "2025-06-18"  # fallback: initialize + Mcp-Session-Id
DATASET = "cmf_d74_allergen"
PREFIX = "cmf-d74"
SEARCH_LOCATIONS = ["us", "us-central1"]
ROOT = "supplier_spec_feed"
# process display name -> (location, [(source table, target table)])
PROCESSES = {
    f"{PREFIX} recipe sync": ("us-central1", [("supplier_spec_feed", "recipe_master"),
                                               ("recipe_master", "nutrition_facts")]),
    f"{PREFIX} shelf label print": ("us-central1", [("nutrition_facts", "shelf_labels"),
                                                     ("recipe_master", "shelf_labels")]),
    f"{PREFIX} produce price sync": ("us-central1", [("produce_cost_feed", "price_book")]),
    f"{PREFIX} online catalog": ("us", [("recipe_master", "online_catalog"),
                                        ("nutrition_facts", "online_catalog"),
                                        ("online_catalog", "allergen_filter_index")]),
}
RUNS_PROCESS = f"{PREFIX} shelf label print"  # list_runs target (regional, us-central1)


def all_links() -> list[tuple[str, str, str]]:
    return [(loc, s, t) for loc, links in PROCESSES.values() for s, t in links]


def walk(root: str, locations: list[str], max_depth: int = 10) -> list[dict]:
    """Breadth-first downstream walk over the links stored in `locations` (depth 1 = touches the root)."""
    links = [x for x in all_links() if x[0] in locations]
    out, frontier, seen = [], {root}, {root}
    for depth in range(1, max_depth + 1):
        nxt = set()
        for loc, s, t in links:
            if s in frontier and not any(o["source"] == s and o["target"] == t for o in out):
                out.append({"source": s, "target": t, "depth": depth, "location": loc})
                if t not in seen:
                    nxt.add(t)
                    seen.add(t)
        if not nxt:
            break
        frontier = nxt
    return sorted(out, key=lambda o: (o["depth"], o["source"], o["target"]))


def plan() -> dict:
    both = walk(ROOT, SEARCH_LOCATIONS)
    central = walk(ROOT, ["us-central1"])
    procs = sorted({name for name, (loc, links) in PROCESSES.items()
                    for s, t in links if any(o["source"] == s and o["target"] == t for o in both)})
    return {"both": both, "central": central, "processes": procs}


def summarise(p: dict) -> dict:
    tables = sorted({o["target"] for o in p["both"]})
    central = sorted({o["target"] for o in p["central"]})
    return {
        "engine": "Local breadth-first walk / Data Lineage remote MCP server tools search_lineage and list_runs (cloud)",
        "processes_written": len(PROCESSES), "links_written": len(all_links()),
        "root": ROOT, "locations": SEARCH_LOCATIONS,
        "search_lineage": {"links": len(p["both"]), "tables_to_recheck": tables,
                           "max_depth": max(o["depth"] for o in p["both"]),
                           "processes_on_path": p["processes"]},
        "us_central1_only": {"links": len(p["central"]), "tables": central,
                             "missed": sorted(set(tables) - set(central))},
        "list_runs": {"process": RUNS_PROCESS, "runs": 1},
        "headline": f"Sesame in the brioche bun: one MCP search_lineage call finds {len(tables)} tables to re-check "
                    f"(depth {max(o['depth'] for o in p['both'])}) across 2 locations; us-central1 alone misses "
                    f"{len(set(tables) - set(central))}",
    }


# ---------------------------------------------------------------- cloud plumbing
def _token() -> str:
    return subprocess.run(["gcloud", "auth", "print-access-token"], check=True, capture_output=True,
                          text=True).stdout.strip()


def http(method: str, url: str, body: bytes | None = None, headers: dict | None = None) -> tuple[int, dict, bytes]:
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    if h.pop("auth", "yes") == "yes":
        h["Authorization"] = f"Bearer {_token()}"
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


def error_text(out: bytes) -> str:
    try:
        err = json.loads(out)
        err = err[0] if isinstance(err, list) else err
        return str(err["error"]["message"])[:300]
    except Exception:  # noqa: BLE001
        return out[:300].decode(errors="replace")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def jsonrpc_body(raw: bytes, ctype: str) -> dict:
    """A JSON-RPC response, sent as JSON or as one server-sent event."""
    text = raw.decode(errors="replace").strip()
    if "event-stream" in (ctype or "") or text.startswith(("event:", "data:")):
        datas = [ln[5:].strip() for ln in text.splitlines() if ln.startswith("data:")]
        for d in reversed(datas):
            try:
                v = json.loads(d)
                if isinstance(v, dict) and ("result" in v or "error" in v):
                    return v
            except ValueError:
                continue
        return {}
    return json.loads(text) if text else {}


def snake(name: str) -> str:
    return "".join("_" + c.lower() if c.isupper() else c for c in name)


def adapt(value, props: dict | None):
    """Name the arguments the way the tool's input schema does (camelCase or snake_case)."""
    if not isinstance(value, dict):
        return value
    props = props or {}
    out = {}
    for k, v in value.items():
        key = k if k in props or snake(k) not in props else snake(k)
        sub = props.get(key, {})
        out[key] = adapt(v, sub.get("properties")) if isinstance(v, dict) else v
    return out


def tool_payload(result: dict):
    """structuredContent if present, else the JSON in the text content."""
    if "structuredContent" in result:
        return result["structuredContent"]
    texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
    vals = []
    for t in texts:
        try:
            vals.append(json.loads(t))
        except ValueError:
            vals.append(t)
    return vals[0] if len(vals) == 1 else vals


def find_dicts(v, pred) -> list[dict]:
    out = []
    if isinstance(v, dict):
        if pred(v):
            out.append(v)
        for x in v.values():
            out += find_dicts(x, pred)
    elif isinstance(v, list):
        for x in v:
            out += find_dicts(x, pred)
    return out


def _fqn(e) -> str:
    if isinstance(e, dict):
        return str(e.get("fullyQualifiedName") or e.get("fully_qualified_name") or "")
    return str(e or "")


class Cloud:
    def __init__(self, project: str, transport=None, sleep=time.sleep):
        self.project, self.t, self.sleep = project, transport or http, sleep
        self.protocol, self.session, self.n = PROTOCOL, None, 0

    # ---- Data Lineage REST (writes custom lineage, cleanup)
    def fqn(self, table: str) -> str:
        return f"bigquery:{self.project}.{DATASET}.{table}"

    def rest(self, method, url, body=None, ok=(200,)) -> dict:
        for attempt in range(5):
            s, _, out = self.t(method, url, json.dumps(body).encode() if body is not None else None, None)
            if s not in (429, 503):
                break
            self.sleep(10 * (attempt + 1))
        if s not in ok:
            raise ApiError(s, error_text(out))
        return json.loads(out) if out.strip() else {}

    def wait(self, op: dict):
        for i in range(40):
            if op.get("done") or "/operations/" not in op.get("name", ""):
                if "error" in op:
                    raise ApiError(op["error"].get("code", 0), op["error"].get("message", "")[:300])
                return
            self.sleep(min(2 + 2 * i, 10))
            op = self.rest("GET", f"{API}/{op['name']}")
        raise ApiError(0, "operation did not finish in time")

    def base(self, loc: str) -> str:
        return f"{API}/projects/{self.project}/locations/{loc}"

    def cleanup(self) -> int:
        n = 0
        for loc in sorted({loc for loc, _ in PROCESSES.values()}):
            out = self.rest("GET", f"{self.base(loc)}/processes?pageSize=100")
            for p in out.get("processes", []):
                if p.get("displayName", "").startswith(PREFIX):
                    self.wait(self.rest("DELETE", f"{API}/{p['name']}?allowMissing=true", ok=(200, 204)))
                    n += 1
        return n

    def write(self) -> dict:
        names = {}
        for display, (loc, links) in PROCESSES.items():
            proc = self.rest("POST", f"{self.base(loc)}/processes",
                             {"displayName": display, "attributes": {"program": "cloud-microfeatures", "day": "74"}})
            names[display] = proc["name"]
            t0 = _now()
            run = self.rest("POST", f"{API}/{proc['name']}/runs",
                            {"displayName": f"{display} run", "startTime": t0, "endTime": _now(),
                             "state": "COMPLETED"})
            self.rest("POST", f"{API}/{run['name']}/lineageEvents",
                      {"links": [{"source": {"fullyQualifiedName": self.fqn(s)},
                                  "target": {"fullyQualifiedName": self.fqn(t)}} for s, t in links],
                       "startTime": t0, "endTime": _now()})
        return names

    # ---- MCP (JSON-RPC over HTTP)
    def rpc(self, method: str, params: dict | None = None, auth: bool = True, extra: dict | None = None) -> dict:
        self.n += 1
        params = dict(params or {})
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": self.protocol,
                   "auth": "yes" if auth else "no"}
        if self.protocol == PROTOCOL:
            headers["Mcp-Method"] = method
            params["_meta"] = {"io.modelcontextprotocol/protocolVersion": PROTOCOL,
                               "io.modelcontextprotocol/clientCapabilities": {}}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        headers.update(extra or {})
        body = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}
        for attempt in range(4):
            s, h, out = self.t("POST", MCP, json.dumps(body).encode(), headers)
            if s not in (429, 503):
                break
            self.sleep(10 * (attempt + 1))
        if s not in (200, 202):
            raise ApiError(s, error_text(out))
        if h.get("mcp-session-id"):
            self.session = h["mcp-session-id"]
        msg = jsonrpc_body(out, h.get("content-type", ""))
        if "error" in msg:
            raise ApiError(msg["error"].get("code", 0), str(msg["error"].get("message", ""))[:300])
        return msg.get("result", {})

    def tools(self) -> dict:
        try:
            res = self.rpc("tools/list", auth=False)
        except ApiError:
            res = None
        if not res or "tools" not in res:  # an older protocol: initialize first
            self.protocol = LEGACY_PROTOCOL
            self.rpc("initialize", {"protocolVersion": LEGACY_PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "cloud-microfeatures", "version": "74"}})
            try:
                self.rpc("notifications/initialized")
            except (ApiError, ValueError):
                pass
            res = self.rpc("tools/list")
        return {t["name"]: t for t in res.get("tools", [])}

    def call(self, tools: dict, name: str, args: dict, extra: dict | None = None):
        props = (tools[name].get("inputSchema") or {}).get("properties")
        res = self.rpc("tools/call", {"name": name, "arguments": adapt(args, props)}, extra=extra)
        if res.get("isError"):
            raise ApiError(0, f"{name}: {json.dumps(tool_payload(res))[:300]}")
        return tool_payload(res)

    def search(self, tools: dict, locations: list[str]) -> tuple[list[dict], list[str]]:
        # the request's own location (global, the endpoint's) must be in the searched list (the API said so with a
        # 400 on 2026-12-17); no lineage lives in global here, so adding it changes no answer
        args = {"parent": f"projects/{self.project}/locations/global", "locations": ["global"] + locations,
                "rootCriteria": {"entities": {"entities": [{"fullyQualifiedName": self.fqn(ROOT)}]}},
                "direction": "DOWNSTREAM", "limits": {"maxDepth": 10, "maxResults": 1000}}
        payload = self.call(tools, "search_lineage", args,
                            extra={"X-Goog-FieldMask": "links,links.processes.process,unreachable"})
        raw = find_dicts(payload, lambda d: "source" in d and "target" in d)
        links = {}
        for lk in raw:
            s, t = _fqn(lk["source"]), _fqn(lk["target"])
            if DATASET in s and DATASET in t:
                key = (s.rsplit(".", 1)[-1], t.rsplit(".", 1)[-1])
                links[key] = {"source": key[0], "target": key[1], "depth": int(lk.get("depth", 0) or 0),
                              "location": str(lk.get("location", "")).rsplit("/", 1)[-1]}
        procs = sorted({d["displayName"] for d in find_dicts(payload, lambda d: "displayName" in d)
                        if str(d["displayName"]).startswith(PREFIX)})
        return sorted(links.values(), key=lambda o: (o["depth"], o["source"], o["target"])), procs

    def runs(self, tools: dict, process: str, region: str | None) -> list[dict]:
        extra = {"Mcp-Param-Region": region} if region else None
        payload = self.call(tools, "list_runs", {"parent": process}, extra=extra)
        return find_dicts(payload, lambda d: "/runs/" in str(d.get("name", "")))


def pairs(links: list[dict]) -> list[tuple[str, str]]:
    return sorted((x["source"], x["target"]) for x in links)


def api_not_ready(e: ApiError) -> bool:
    t = str(e).lower()
    return e.status == 403 and ("has not been used" in t or "is disabled" in t or "service_disabled" in t)


def run_cloud(c: Cloud, number: str | None = None, wait_s: int = 240, enable_wait_s: int = 420) -> int:
    p = plan()
    redact = lambda s: s.replace(c.project, "<project>").replace(number or "\0", "<number>")  # noqa: E731
    try:
        deadline = time.monotonic() + enable_wait_s
        while True:  # a freshly enabled API can answer 403 SERVICE_DISABLED for a few minutes
            try:
                c.cleanup()
                break
            except ApiError as e:
                if not api_not_ready(e) or time.monotonic() > deadline:
                    raise
                c.sleep(30)
        names = c.write()
        tools = c.tools()
        missing = [t for t in ("search_lineage", "list_runs") if t not in tools]
        if missing:
            print(f"::error title={TITLE}::the MCP server lists {sorted(tools)}; missing {missing}")
            return 1
        deadline = time.monotonic() + wait_s
        while True:  # links can take a moment to become searchable
            both, procs = c.search(tools, SEARCH_LOCATIONS)
            central, _ = c.search(tools, ["us-central1"])
            ok = pairs(both) == pairs(p["both"]) and pairs(central) == pairs(p["central"])
            if ok or time.monotonic() > deadline:
                break
            c.sleep(20)
        if not ok:
            print(f"::error title={TITLE} search_lineage differs from local::got {pairs(both)} want "
                  f"{pairs(p['both'])}; us-central1 got {pairs(central)} want {pairs(p['central'])}"[:900])
            return 1
        runs = c.runs(tools, names[RUNS_PROCESS], "us-central1")
        if len(runs) != 1:
            print(f"::error title={TITLE} list_runs differs from local::{len(runs)} runs for '{RUNS_PROCESS}', want 1")
            return 1
        try:
            c.runs(tools, names[RUNS_PROCESS], None)
            no_region = "answered without Mcp-Param-Region"
        except ApiError as e:
            no_region = f"refused without Mcp-Param-Region ({redact(str(e))[:120]})"
        depth_same = [x["depth"] for x in both] == [x["depth"] for x in p["both"]]
        tables = sorted({x["target"] for x in both})
        print(f"::notice title={TITLE}: lineage MCP server::tools/list: {', '.join(sorted(tools))}. search_lineage "
              f"from {ROOT} over us + us-central1: {len(both)} links, {len(tables)} tables to re-check "
              f"({', '.join(tables)}) = local (depths {'= local' if depth_same else 'differ'}); us-central1 alone: "
              f"{len(central)} links = local")
        proc_note = (f"processes with the field mask: {', '.join(procs)} "
                     f"({'= local' if procs == p['processes'] else 'local: ' + ', '.join(p['processes'])})"
                     if procs else "no process display names in the response")
        print(f"::notice title={TITLE}: list_runs and processes::list_runs on the global endpoint with "
              f"Mcp-Param-Region us-central1: 1 run = local; {no_region}. {proc_note}")
        return 0
    except ApiError as e:
        print(f"::error title={TITLE} failed::{redact(str(e))[:700]}")
        return 1
    finally:
        try:
            n = c.cleanup()
            print(f"::notice title={TITLE} cleanup::{n} lineage processes (with their runs and events) deleted")
        except ApiError as e:
            print(f"::warning title={TITLE} cleanup::{redact(str(e))[:500]}")


def main(argv) -> int:
    if "--cloud" in argv:
        return run_cloud(Cloud(os.environ["GCP_PROJECT_ID"]), os.environ.get("GCP_PROJECT_NUMBER") or None)
    result = summarise(plan())
    (HERE / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
