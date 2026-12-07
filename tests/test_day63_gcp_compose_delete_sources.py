"""Day 63 Google Cloud: the compaction plan is current in result.json, the daily files are valid one-header CSVs, and
the cloud runner compacts the old way (compose, then delete: parts end up soft deleted) and the new way (compose with
deleteSourceObjects: parts hard deleted) against a fake Cloud Storage JSON API with soft delete. No credentials."""
import csv
import importlib.util
import io
import json
import urllib.parse
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-63-pos-part-compaction"
spec = importlib.util.spec_from_file_location("day63_compact", FEATURE / "compact_parts.py")
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_json_is_current():
    assert {k: v for k, v in RESULT.items() if k != "engine"} == json.loads(json.dumps(cp.summarise()))


def test_plan_headlines():
    assert RESULT["parts_uploaded"] == 48 and RESULT["daily_files"] == 6
    assert RESULT["old_way"]["calls"] == 27 and RESULT["old_way"]["soft_deleted_parts"] == 24
    assert RESULT["new_way"]["calls"] == 3 and RESULT["new_way"]["soft_deleted_parts"] == 0
    assert sum(d["pos_rows"] for d in RESULT["daily"]) == RESULT["pos_rows"]
    assert all(d["parts"] <= 32 for d in RESULT["daily"])            # compose's source limit


def test_crc32c_matches_the_standard_check_value():
    assert cp.crc32c(b"123456789") == 0xE3069283


def test_daily_files_are_valid_csv_with_one_header():
    for name, c in cp.plan()["composites"].items():
        rows = list(csv.DictReader(io.StringIO(c["data"].decode())))
        assert rows and all(r["ts"].startswith(c["day"]) for r in rows), name
        assert c["data"].decode().count("ts,store,") == 1


class FakeGcs:
    """In-memory buckets with soft delete: DELETE keeps a soft-deleted copy, compose honours deleteSourceObjects
    (sources hard deleted) and generation preconditions."""

    def __init__(self, ignore_delete_sources=False):
        self.buckets, self.calls, self.gen, self.ignore = {}, [], 1000, ignore_delete_sources

    def __call__(self, method, url, body, ctype):
        u = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(u.query)
        parts = [urllib.parse.unquote(x) for x in u.path.split("/storage/v1/")[-1].split("/")]
        self.calls.append((method, parts[2:], json.loads(body) if body and ctype == "application/json" else None))
        if method == "POST" and parts == ["b"]:
            b = json.loads(body)
            assert int(b["softDeletePolicy"]["retentionDurationSeconds"]) == 7 * 86400
            self.buckets[b["name"]] = {"live": {}, "soft": []}
            return 200, json.dumps({"name": b["name"]}).encode()
        if method == "GET" and parts == ["b"]:
            return 200, json.dumps({"items": [{"name": n} for n in self.buckets if n.startswith(qs["prefix"][0])]}).encode()
        bk = self.buckets.get(parts[1])
        if bk is None:
            return 404, b'{"error":{"message":"bucket not found"}}'
        if "/upload/" in u.path:
            self.gen += 1
            bk["live"][qs["name"][0]] = (body, self.gen, 0)
            return 200, json.dumps({"name": qs["name"][0], "generation": str(self.gen)}).encode()
        if len(parts) == 5 and parts[4] == "compose" and method == "POST":
            req = json.loads(body)
            srcs = req["sourceObjects"]
            if len(srcs) > 32:
                return 400, b'{"error":{"message":"too many sources"}}'
            for s in srcs:
                if s["name"] not in bk["live"]:
                    return 404, b'{"error":{"message":"source not found"}}'
                if str(bk["live"][s["name"]][1]) != s["objectPreconditions"]["ifGenerationMatch"]:
                    return 412, b'{"error":{"message":"precondition failed"}}'
            data = b"".join(bk["live"][s["name"]][0] for s in srcs)
            self.gen += 1
            bk["live"][parts[3]] = (data, self.gen, len(srcs))
            if req.get("deleteSourceObjects") and not self.ignore:
                for s in srcs:
                    del bk["live"][s["name"]]                         # hard delete: no soft-deleted copy
            return 200, json.dumps({"name": parts[3]}).encode()
        if parts[2:] == ["o"] and method == "GET":
            if qs.get("softDeleted") == ["true"]:
                return 200, json.dumps({"items": [{"name": n} for n in bk["soft"]]}).encode()
            items = [{"name": n, "size": str(len(d)), "crc32c": cp.crc32c_b64(d), "componentCount": cc or None}
                     for n, (d, g, cc) in bk["live"].items()]
            for it in items:
                if it["componentCount"] is None:
                    del it["componentCount"]
            return 200, json.dumps({"items": items}).encode()
        if len(parts) == 4 and parts[2] == "o" and method == "DELETE":
            if bk["live"].pop(parts[3], None) is not None:
                bk["soft"].append(parts[3])
            return 204, b""
        if len(parts) == 2 and method == "DELETE":
            if bk["live"]:
                return 409, b'{"error":{"message":"bucket not empty"}}'
            del self.buckets[parts[1]]
            return 204, b""
        return 400, json.dumps({"error": {"message": f"unexpected {method} {parts}"}}).encode()


def test_cloud_run_against_fake(capsys):
    fake = FakeGcs()
    fake.buckets["cmf-d63-leftover"] = {"live": {"x.csv": (b"1", 1, 0)}, "soft": []}
    g = cp.Gcs("demo-project", transport=fake)
    assert cp.run_cloud(g, "us-central1", bucket="cmf-d63-test") == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "27 calls" in out and "24 parts" in out and "): 3 calls, 0 soft-deleted" in out
    assert fake.buckets == {} and "demo-project" not in out
    composes = [c[2] for c in fake.calls if c[1][-1:] == ["compose"]]
    assert len(composes) == 6 and sum(1 for b in composes if b.get("deleteSourceObjects") is True) == 3
    assert all(len(b["sourceObjects"]) == 8 for b in composes)


def test_cloud_run_catches_sources_left_behind(capsys):
    fake = FakeGcs(ignore_delete_sources=True)
    g = cp.Gcs("demo-project", transport=fake)
    assert cp.run_cloud(g, "us-central1", bucket="cmf-d63-test") == 1
    out = capsys.readouterr().out
    assert "::error" in out and "live objects 30 != 6" in out and "cmf-d63-test" not in out


def test_redact(monkeypatch):
    monkeypatch.setenv("GCP_PROJECT_ID", "my-proj-123")
    assert cp.redact("gs://cmf-d63-abc123/x in my-proj-123 by sa@x.iam.gserviceaccount.com") == \
        "gs://<bucket>/x in <project> by <account>"
