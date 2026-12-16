"""Day 72 (Google Cloud): grocery feed-to-report relationships as a custom entry link type in Knowledge Catalog.

  python feed_links.py --local   # build the plan, check it against the documented rules and answer "what feeds the
                                 # margin report?" by walking the links; writes result.json
  python feed_links.py --cloud   # create two entry types, a custom entry group with 6 entries, the custom directed
                                 # entry link type cmf-d72-feeds-into and 4 entry links through the Dataplex REST API;
                                 # read the links back, require them (and the upstream walk) to equal the plan, then
                                 # delete everything (also leftovers from an interrupted earlier run)

New feature (Knowledge Catalog release notes, 2026-11-30, GA): **entry link types and entry links**: besides the system
link types (synonym, related, definition, schema-join) you can define your own relationship templates, directed
(source -> target) or undirected, each side limited to allowed entry types, and connect catalog entries with them.

Documented rules the planner enforces: a directed link has one SOURCE and one TARGET reference and lives in the source
entry's entry group and location; an entry can't link to itself; the source entry's type must be in the link type's
`directed.source.allowedTypes`; the link type is in `global` or the link's region.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Google Cloud day 72"
API = "https://dataplex.googleapis.com/v1"
FEED_TYPE = "cmf-d72-grocery-feed"
REPORT_TYPE = "cmf-d72-grocery-report"
GROUP = "cmf-d72-grocery-catalog"
LINK_TYPE = "cmf-d72-feeds-into"

ENTRIES = [  # id, entry type, display name, source system
    ("anteater-scan-export", FEED_TYPE, "ANTeater scan export", "ANTeater"),
    ("off-daily-delta", FEED_TYPE, "Open Food Facts daily delta", "Open Food Facts"),
    ("supplier-price-book", FEED_TYPE, "Supplier price book", "Supplier EDI"),
    ("store-planogram", FEED_TYPE, "Store planogram", "Space planning"),
    ("replenishment-orders", REPORT_TYPE, "Store replenishment orders", "Replenishment"),
    ("margin-report", REPORT_TYPE, "Weekly category margin report", "Finance"),
]
LINKS = [  # link id, source entry, target entry
    ("scans-to-replenishment", "anteater-scan-export", "replenishment-orders"),
    ("planogram-to-replenishment", "store-planogram", "replenishment-orders"),
    ("price-book-to-margin", "supplier-price-book", "margin-report"),
    ("off-to-price-book", "off-daily-delta", "supplier-price-book"),
]
# Links the rules turn away: a report as the source (only feeds may feed something), and a self-link.
REFUSED = [
    ("margin-to-replenishment", "margin-report", "replenishment-orders", "source type not allowed"),
    ("price-book-to-itself", "supplier-price-book", "supplier-price-book", "an entry can't link to itself"),
]


def type_of(entry: str) -> str:
    return next(t for e, t, _, _ in ENTRIES if e == entry)


def check_link(src: str, dst: str, allowed_sources=(FEED_TYPE,)) -> str | None:
    if src == dst:
        return "an entry can't link to itself"
    if type_of(src) not in allowed_sources:
        return "source type not allowed"
    return None


def upstream(links: list[tuple[str, str]], entry: str) -> list[str]:
    """Every entry that feeds `entry`, directly or through other entries (walks targets back to sources)."""
    seen, todo = set(), [entry]
    while todo:
        cur = todo.pop()
        for s, t in links:
            if t == cur and s not in seen:
                seen.add(s)
                todo.append(s)
    return sorted(seen)


def plan() -> dict:
    accepted = [(i, s, t) for i, s, t in LINKS if check_link(s, t) is None]
    assert len(accepted) == len(LINKS)
    refused = [{"id": i, "source": s, "target": t, "why": check_link(s, t)} for i, s, t, _ in REFUSED]
    assert [r["why"] for r in refused] == [w for *_, w in REFUSED]
    pairs = [(s, t) for _, s, t in accepted]
    return {
        "links": sorted([s, t] for s, t in pairs),
        "refused": refused,
        "upstream": {"margin-report": upstream(pairs, "margin-report"),
                     "replenishment-orders": upstream(pairs, "replenishment-orders")},
    }


def summarise(p: dict) -> dict:
    return {
        "engine": "Local planner over the documented entry link rules / Dataplex REST API (cloud)",
        "location": "us-central1",
        "entry_link_type": {"id": LINK_TYPE, "directed": True, "source_allowed": [FEED_TYPE],
                            "target_allowed": "all types"},
        "entries": len(ENTRIES),
        "feeds": sum(t == FEED_TYPE for _, t, _, _ in ENTRIES),
        "reports": sum(t == REPORT_TYPE for _, t, _, _ in ENTRIES),
        "links": p["links"],
        "refused_by_rules": p["refused"],
        "upstream": p["upstream"],
    }


# ---------------------------------------------------------------- cloud (Dataplex REST)
def _token() -> str:
    return subprocess.run(["gcloud", "auth", "print-access-token"], check=True, capture_output=True,
                          text=True).stdout.strip()


def http(method: str, url: str, body: bytes | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


def error_text(out: bytes) -> str:
    try:
        return json.loads(out)["error"]["message"][:300]
    except Exception:  # noqa: BLE001
        return out[:300].decode(errors="replace")


class Dataplex:
    """The Dataplex calls this day needs. `transport` is swapped for a fake in the local test."""

    def __init__(self, project: str, location: str, transport=None, sleep=time.sleep):
        self.project, self.location = project, location
        self.t, self.sleep = transport or http, sleep
        self.retries = 0
        self.base = f"{API}/projects/{project}/locations/{location}"

    def name(self, kind: str, rid: str) -> str:
        return f"projects/{self.project}/locations/{self.location}/{kind}/{rid}"

    def entry(self, eid: str) -> str:
        return f"{self.name('entryGroups', GROUP)}/entries/{eid}"

    def call(self, method, url, body=None, ok=(200,)):
        for attempt in range(6):  # per-minute request quota: back off on 429
            s, out = self.t(method, url, json.dumps(body).encode() if body is not None else None)
            if s != 429:
                break
            self.retries += 1
            self.sleep(15 * (attempt + 1))
        if s not in ok:
            raise ApiError(s, error_text(out))
        return json.loads(out) if out.strip() else {}

    def wait(self, op: dict) -> dict:
        for i in range(60):
            if op.get("done"):
                if "error" in op:
                    raise ApiError(op["error"].get("code", 0), op["error"].get("message", "")[:300])
                return op.get("response", {})
            if not op.get("name") or "/operations/" not in op.get("name", ""):
                return op
            self.sleep(min(3 + 2 * i, 15))
            op = self.call("GET", f"{API}/{op['name']}")
        raise ApiError(0, "operation did not finish in time")

    def gone(self, url):
        try:
            out = self.call("DELETE", url, ok=(200, 204))
            if "/operations/" in out.get("name", ""):
                self.wait(out)
        except ApiError as e:
            if e.status != 404:
                raise

    # resources
    def create_entry_type(self, tid: str, display: str):
        self.wait(self.call("POST", f"{self.base}/entryTypes?entryTypeId={tid}",
                            {"displayName": display, "description": "cloud-microfeatures day 72"}))

    def create_group(self):
        self.wait(self.call("POST", f"{self.base}/entryGroups?entryGroupId={GROUP}",
                            {"displayName": "Grocery catalog", "description": "Feeds and the reports they feed "
                                                                              "(cloud-microfeatures day 72)"}))

    def create_entry(self, eid: str, etype: str, display: str, system: str):
        self.call("POST", f"{self.base}/entryGroups/{GROUP}/entries?entryId={eid}",
                  {"entryType": self.name("entryTypes", etype),
                   "entrySource": {"displayName": display, "system": system}})

    def link_type_body(self) -> dict:
        return {"displayName": "Feeds into",
                "description": "A grocery data feed is read to build the target (cloud-microfeatures day 72)",
                "directed": {"source": {"allowedTypes": {"names": [self.name("entryTypes", FEED_TYPE)]}},
                             "target": {"allowAllTypes": True}}}

    def create_link_type(self):
        self.wait(self.call("POST", f"{self.base}/entryLinkTypes?entryLinkTypeId={LINK_TYPE}", self.link_type_body()))

    def create_link(self, lid: str, src: str, dst: str):
        return self.call("POST", f"{self.base}/entryGroups/{GROUP}/entryLinks?entryLinkId={lid}",
                         {"entryLinkType": self.name("entryLinkTypes", LINK_TYPE),
                          "entryReferences": [{"name": self.entry(src), "type": "SOURCE"},
                                              {"name": self.entry(dst), "type": "TARGET"}]})

    def get_link(self, lid: str) -> dict:
        return self.call("GET", f"{self.base}/entryGroups/{GROUP}/entryLinks/{lid}")

    def cleanup(self):
        for lid, *_ in LINKS + [(i, s, t) for i, s, t, _ in REFUSED]:
            self.gone(f"{self.base}/entryGroups/{GROUP}/entryLinks/{lid}")
        self.gone(f"{self.base}/entryLinkTypes/{LINK_TYPE}")
        for eid, *_ in ENTRIES:
            self.gone(f"{self.base}/entryGroups/{GROUP}/entries/{eid}")
        self.gone(f"{self.base}/entryGroups/{GROUP}")
        for tid in (FEED_TYPE, REPORT_TYPE):
            self.gone(f"{self.base}/entryTypes/{tid}")


def ends(link: dict) -> tuple[str, str] | None:
    """(source entry id, target entry id) of a link as read back, whatever form the project takes in the names."""
    refs = {r.get("type"): r.get("name", "").rsplit("/", 1)[-1] for r in link.get("entryReferences", [])}
    if "SOURCE" in refs and "TARGET" in refs:
        return refs["SOURCE"], refs["TARGET"]
    return None


def run_cloud(dp: Dataplex, number: str | None = None) -> int:
    p = plan()
    redact = lambda s: s.replace(dp.project, "<project>").replace(number or "\0", "<number>")  # noqa: E731
    try:
        dp.cleanup()
        dp.create_entry_type(FEED_TYPE, "Grocery feed")
        dp.create_entry_type(REPORT_TYPE, "Grocery report")
        dp.create_group()
        for e in ENTRIES:
            dp.create_entry(*e)
        dp.create_link_type()
        for lid, s, t in LINKS:
            dp.create_link(lid, s, t)
        read = []
        for lid, *_ in LINKS:
            got = dp.get_link(lid)
            if not got.get("entryLinkType", "").endswith(f"/entryLinkTypes/{LINK_TYPE}"):
                raise ApiError(0, f"link {lid} has type {got.get('entryLinkType', '').rsplit('/', 1)[-1]}")
            read.append(list(ends(got) or ("?", "?")))
        read.sort()
        pairs = [tuple(x) for x in read]
        cloud_up = {e: upstream(pairs, e) for e in p["upstream"]}
        # the two links the rules turn away: reported, not compared (the docs don't give the error codes)
        refused = {}
        for lid, s, t, _ in REFUSED:
            try:
                dp.create_link(lid, s, t)
                refused[lid] = "accepted"
            except ApiError as e:
                refused[lid] = f"refused {e.status}"
        errors = []
        if read != p["links"]:
            errors.append(f"links {read} != plan {p['links']}")
        if cloud_up != p["upstream"]:
            errors.append(f"upstream {cloud_up} != plan {p['upstream']}")
        if errors:
            print(f"::error title={TITLE} differs from the plan::{redact('; '.join(errors))[:900]}")
            return 1
        print(f"::notice title={TITLE}: custom entry link type::{LINK_TYPE} (directed, source: feeds only) links "
              f"{len(read)} feed->report/feed pairs = plan; upstream of margin-report = "
              f"{', '.join(cloud_up['margin-report'])}; upstream of replenishment-orders = "
              f"{', '.join(cloud_up['replenishment-orders'])} = plan"
              + (f"; {dp.retries} quota retries" if dp.retries else ""))
        print(f"::notice title={TITLE}: links the rules turn away::"
              + "; ".join(f"{k}: {v}" for k, v in refused.items()))
        # documented: deleting a custom link type deletes its links
        dp.gone(f"{dp.base}/entryLinkTypes/{LINK_TYPE}")
        left = 0
        for lid, *_ in LINKS:
            try:
                dp.get_link(lid)
                left += 1
            except ApiError as e:
                if e.status != 404:
                    raise
        print(f"::notice title={TITLE}: link type deleted::{left} of {len(LINKS)} links still readable right after "
              f"the link type's delete operation finished")
        return 0
    except ApiError as e:
        print(f"::error title={TITLE} failed::{redact(str(e))[:700]}")
        return 1
    finally:
        try:
            dp.cleanup()
            print(f"::notice title={TITLE} cleanup::links, link type, entries, entry group and entry types deleted")
        except ApiError as e:
            print(f"::warning title={TITLE} cleanup::{redact(str(e))[:500]}")


def main(argv) -> int:
    if "--cloud" in argv:
        project = os.environ["GCP_PROJECT_ID"]
        number = os.environ.get("GCP_PROJECT_NUMBER") or None
        return run_cloud(Dataplex(project, os.environ.get("GCP_REGION", "us-central1")), number)
    result = summarise(plan())
    (HERE / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"links": len(result["links"]), "upstream": result["upstream"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
