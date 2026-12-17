"""Day 73 (Google Cloud): trace a supplier lot recall through lineage that lives in three locations with ONE call to
**multi-region lineage search** (`searchLineageStreaming`, Data Lineage API; GA in the Knowledge Catalog release notes
on 2026-12-11).

  python recall_lineage.py           # local: the recall graph, the breadth-first walks the search should return, and
                                     # what a single-location search would miss; writes result.json
  python recall_lineage.py --cloud   # write the same lineage with the Data Lineage API (processes, runs, lineage
                                     # events) in us-east1, us-central1 and the us multi-region, search it with
                                     # searchLineageStreaming, require the links to equal the local walks, delete it

Lineage is stored where the process ran. A recall of supplier lot L-4471 (romaine) touches the east DC (us-east1), the
central DC and its stores (us-central1) and the store sales and recall notice list (us multi-region). Searching one
location sees only that location's links; the streaming search walks all listed locations breadth-first in one request.

Every entity is a BigQuery-style name in dataset `cmf_d73_recall`; the lineage events are written by hand (custom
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
TITLE = "Google Cloud day 73"
API = "https://datalineage.googleapis.com/v1"
DATASET = "cmf_d73_recall"
PREFIX = "cmf-d73"
SEARCH_LOCATIONS = ["us", "us-central1", "us-east1"]
# process display name -> (location, [(source table, target table)])
PROCESSES = {
    f"{PREFIX} east DC receiving": ("us-east1", [("supplier_lot_feed", "dc_east_receipts")]),
    f"{PREFIX} central DC receiving": ("us-central1", [("supplier_lot_feed", "dc_central_receipts"),
                                                       ("dc_central_receipts", "store_stock_chi")]),
    f"{PREFIX} central bakery": ("us-central1", [("flour_lot_feed", "bakery_production")]),
    f"{PREFIX} store sales": ("us", [("dc_east_receipts", "store_stock_nyc"),
                                     ("store_stock_nyc", "pos_sales_nyc"),
                                     ("store_stock_chi", "pos_sales_chi"),
                                     ("pos_sales_chi", "recall_notice_list"),
                                     ("pos_sales_nyc", "recall_notice_list")]),
}
QUERIES = [  # (name, root table, direction, locations searched)
    ("recall downstream, all locations", "supplier_lot_feed", "DOWNSTREAM", SEARCH_LOCATIONS),
    ("recall downstream, us-central1 only", "supplier_lot_feed", "DOWNSTREAM", ["us-central1"]),
    ("NYC sales upstream, all locations", "pos_sales_nyc", "UPSTREAM", SEARCH_LOCATIONS),
]


def all_links() -> list[tuple[str, str, str]]:
    """(location, source, target) for every link written."""
    return [(loc, s, t) for loc, links in PROCESSES.values() for s, t in links]


def walk(root: str, direction: str, locations: list[str], max_depth: int = 10) -> list[dict]:
    """Breadth-first walk over the links stored in `locations`, as searchLineageStreaming documents it: every link
    reached, with its depth (1 = touches the root) and the location it lives in."""
    links = [x for x in all_links() if x[0] in locations]
    out, frontier, seen = [], {root}, {root}
    for depth in range(1, max_depth + 1):
        nxt = set()
        for loc, s, t in links:
            near, far = (s, t) if direction == "DOWNSTREAM" else (t, s)
            if near in frontier and not any(o["source"] == s and o["target"] == t for o in out):
                out.append({"source": s, "target": t, "depth": depth, "location": loc})
                if far not in seen:
                    nxt.add(far)
                    seen.add(far)
        if not nxt:
            break
        frontier = nxt
    return sorted(out, key=lambda o: (o["depth"], o["source"], o["target"]))


def plan() -> dict:
    res = {}
    for name, root, direction, locs in QUERIES:
        w = walk(root, direction, locs)
        ends = {o["target"] if direction == "DOWNSTREAM" else o["source"] for o in w}
        res[name] = {"root": root, "direction": direction, "locations": locs, "links": w,
                     "entities": sorted(ends), "max_depth": max((o["depth"] for o in w), default=0),
                     "link_locations": sorted({o["location"] for o in w})}
    return res


def summarise(p: dict) -> dict:
    full = p["recall downstream, all locations"]
    one = p["recall downstream, us-central1 only"]
    return {
        "engine": "Local breadth-first walk over the documented search / Data Lineage API searchLineageStreaming (cloud)",
        "processes": len(PROCESSES), "links_written": len(all_links()),
        "locations": sorted({loc for loc, _ in PROCESSES.values()}),
        "queries": {k: {"root": v["root"], "direction": v["direction"], "locations": v["locations"],
                        "links": len(v["links"]), "max_depth": v["max_depth"], "entities": v["entities"]}
                    for k, v in p.items()},
        "missed_by_single_location": sorted(set(full["entities"]) - set(one["entities"])),
        "headline": f"Lot recall: {len(full['entities'])} downstream tables in {len(full['link_locations'])} "
                    f"locations from one search (depth {full['max_depth']}); us-central1 alone finds "
                    f"{len(one['entities'])} and misses {len(set(full['entities']) - set(one['entities']))}, "
                    f"including the recall notice list",
    }


# ---------------------------------------------------------------- cloud (Data Lineage REST)
def _token() -> str:
    return subprocess.run(["gcloud", "auth", "print-access-token"], check=True, capture_output=True,
                          text=True).stdout.strip()


def http(method: str, url: str, body: bytes | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


def error_text(out: bytes) -> str:
    try:
        err = json.loads(out)
        err = err[0] if isinstance(err, list) else err
        return err["error"]["message"][:300]
    except Exception:  # noqa: BLE001
        return out[:300].decode(errors="replace")


def stream_chunks(out: bytes) -> list[dict]:
    """A streamed REST response is a JSON array of chunks; tolerate concatenated objects too."""
    text = out.decode().strip()
    if not text:
        return []
    try:
        v = json.loads(text)
        return v if isinstance(v, list) else [v]
    except json.JSONDecodeError:
        dec, i, chunks = json.JSONDecoder(), 0, []
        while i < len(text):
            while i < len(text) and text[i] in " \r\n\t,[]":
                i += 1
            if i >= len(text):
                break
            obj, i = dec.raw_decode(text, i)
            chunks.append(obj)
        return chunks


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Lineage:
    def __init__(self, project: str, transport=None, sleep=time.sleep):
        self.project, self.t, self.sleep = project, transport or http, sleep

    def fqn(self, table: str) -> str:
        return f"bigquery:{self.project}.{DATASET}.{table}"

    def table(self, fqn: str) -> str:
        return fqn.rsplit(".", 1)[-1]

    def call(self, method, url, body=None, ok=(200,)):
        for attempt in range(5):
            s, out = self.t(method, url, json.dumps(body).encode() if body is not None else None)
            if s not in (429, 503):
                break
            self.sleep(10 * (attempt + 1))
        if s not in ok:
            raise ApiError(s, error_text(out))
        return out

    def j(self, *a, **k):
        out = self.call(*a, **k)
        return json.loads(out) if out.strip() else {}

    def wait(self, op: dict):
        for i in range(40):
            if op.get("done") or "/operations/" not in op.get("name", ""):
                if "error" in op:
                    raise ApiError(op["error"].get("code", 0), op["error"].get("message", "")[:300])
                return
            self.sleep(min(2 + 2 * i, 10))
            op = self.j("GET", f"{API}/{op['name']}")
        raise ApiError(0, "operation did not finish in time")

    def base(self, loc: str) -> str:
        return f"{API}/projects/{self.project}/locations/{loc}"

    def cleanup(self) -> int:
        n = 0
        for loc in sorted({loc for loc, _ in PROCESSES.values()}):
            out = self.j("GET", f"{self.base(loc)}/processes?pageSize=100")
            for p in out.get("processes", []):
                if p.get("displayName", "").startswith(PREFIX):
                    self.wait(self.j("DELETE", f"{API}/{p['name']}?allowMissing=true", ok=(200, 204)))
                    n += 1
        return n

    def write(self, display: str, loc: str, links: list[tuple[str, str]]):
        proc = self.j("POST", f"{self.base(loc)}/processes",
                      {"displayName": display, "attributes": {"program": "cloud-microfeatures", "day": "73"}})
        t0 = _now()
        run = self.j("POST", f"{API}/{proc['name']}/runs",
                     {"displayName": f"{display} run", "startTime": t0, "endTime": _now(), "state": "COMPLETED"})
        self.j("POST", f"{API}/{run['name']}/lineageEvents",
               {"links": [{"source": {"fullyQualifiedName": self.fqn(s)},
                           "target": {"fullyQualifiedName": self.fqn(t)}} for s, t in links],
                "startTime": t0, "endTime": _now()})

    def search(self, root: str, direction: str, locations: list[str]) -> tuple[list[dict], list[str]]:
        # the request's own location must be one of the searched locations (the API says so on a 400)
        ploc = "us" if "us" in locations else locations[0]
        body = {"parent": f"projects/{self.project}/locations/{ploc}", "locations": locations,
                "rootCriteria": {"entities": {"entities": [{"fullyQualifiedName": self.fqn(root)}]}},
                "direction": direction, "limits": {"maxDepth": 10, "maxResults": 1000}}
        out = self.call("POST", f"{self.base(ploc)}:searchLineageStreaming", body)
        links, unreachable = [], []
        for c in stream_chunks(out):
            if "error" in c:
                raise ApiError(c["error"].get("code", 0), c["error"].get("message", "")[:300])
            unreachable += c.get("unreachable", [])
            for lk in c.get("links", []):
                s, t = lk.get("source", {}).get("fullyQualifiedName", ""), lk.get("target", {}).get(
                    "fullyQualifiedName", "")
                if DATASET in s and DATASET in t:
                    links.append({"source": self.table(s), "target": self.table(t), "depth": int(lk.get("depth", 0)),
                                  "location": lk.get("location", "").rsplit("/", 1)[-1]})
        uniq = {(x["source"], x["target"]): x for x in links}
        return sorted(uniq.values(), key=lambda o: (o["depth"], o["source"], o["target"])), unreachable


def pairs(links: list[dict]) -> list[tuple[str, str]]:
    return sorted((x["source"], x["target"]) for x in links)


def api_not_ready(e: ApiError) -> bool:
    t = str(e).lower()
    return e.status == 403 and ("has not been used" in t or "is disabled" in t or "service_disabled" in t)


def run_cloud(lin: Lineage, number: str | None = None, wait_s: int = 240, enable_wait_s: int = 420) -> int:
    p = plan()
    redact = lambda s: s.replace(lin.project, "<project>").replace(number or "\0", "<number>")  # noqa: E731
    try:
        # a freshly enabled API can answer 403 SERVICE_DISABLED for a few minutes: wait for it
        enable_deadline = time.monotonic() + enable_wait_s
        while True:
            try:
                lin.cleanup()
                break
            except ApiError as e:
                if not api_not_ready(e) or time.monotonic() > enable_deadline:
                    raise
                lin.sleep(30)
        for display, (loc, links) in PROCESSES.items():
            lin.write(display, loc, links)
        got, problems = {}, []
        deadline = time.monotonic() + wait_s
        while True:  # links can take a moment to become searchable
            got = {name: lin.search(p[name]["root"], p[name]["direction"], p[name]["locations"])
                   for name in p}
            problems = [name for name in p if pairs(got[name][0]) != pairs(p[name]["links"])]
            if not problems or time.monotonic() > deadline:
                break
            lin.sleep(20)
        if problems:
            name = problems[0]
            print(f"::error title={TITLE} search differs from local::{name}: got {pairs(got[name][0])} want "
                  f"{pairs(p[name]['links'])}"[:900])
            return 1
        full, _ = got["recall downstream, all locations"]
        one, _ = got["recall downstream, us-central1 only"]
        up, _ = got["NYC sales upstream, all locations"]
        depth_same = all([x["depth"] for x in got[n][0]] == [x["depth"] for x in p[n]["links"]] for n in p)
        unreachable = sorted({u.rsplit("/", 1)[-1] for n in p for u in got[n][1]})
        print(f"::notice title={TITLE}: one search, three locations::recall of supplier_lot_feed: {len(full)} links "
              f"across {', '.join(sorted({x['location'] for x in full}) or ['?'])} down to recall_notice_list = local "
              f"(depths {'= local' if depth_same else 'differ: ' + str([x['depth'] for x in full])}); us-central1 "
              f"alone: {len(one)} links = local; upstream of pos_sales_nyc: {len(up)} links = local"
              + (f"; unreachable: {', '.join(unreachable)}" if unreachable else ""))
        return 0
    except ApiError as e:
        print(f"::error title={TITLE} failed::{redact(str(e))[:700]}")
        return 1
    finally:
        try:
            n = lin.cleanup()
            print(f"::notice title={TITLE} cleanup::{n} lineage processes (with their runs and events) deleted")
        except ApiError as e:
            print(f"::warning title={TITLE} cleanup::{redact(str(e))[:500]}")


def main(argv) -> int:
    if "--cloud" in argv:
        return run_cloud(Lineage(os.environ["GCP_PROJECT_ID"]), os.environ.get("GCP_PROJECT_NUMBER") or None)
    result = summarise(plan())
    (HERE / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
