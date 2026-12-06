"""Day 62 Google Cloud: the landing-zone retention plan is current in result.json, and the cloud runner retires the
expired days with one folders.deleteRecursive call each against a fake hierarchical-namespace Cloud Storage JSON API
(folders created for every parent prefix, recursive delete as a long-running operation). No credentials."""
import importlib.util
import json
import urllib.parse
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-62-landing-folder-retention"
spec = importlib.util.spec_from_file_location("day62_retire", FEATURE / "retire_folders.py")
rf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rf)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_json_is_current():
    assert {k: v for k, v in RESULT.items() if k != "engine"} == json.loads(json.dumps(rf.summarise()))


def test_plan_headlines():
    assert RESULT["objects_uploaded"] == 29 and RESULT["folders_created"] == 29
    assert [d["folder"] for d in RESULT["retired"]] == [
        "pos/date=2026-11-28/", "pos/date=2026-11-29/", "pos/date=2026-11-30/"]
    assert RESULT["recursive_calls"] == 3 and RESULT["old_way_calls"] == 24
    assert RESULT["objects_after"] == 17 and RESULT["folders_after"] == 17
    assert RESULT["days_kept"] == ["date=2026-12-01", "date=2026-12-02", "date=2026-12-03", "date=2026-12-04"]
    assert "pos/_retention.json" in rf.plan()["kept"]
    assert len(set(rf.files().values())) > 20          # exports differ, so MD5 checks mean something


def test_folders_of():
    assert rf.folders_of(["a/b/c.csv", "a/d.csv", "e.csv"]) == ["a/", "a/b/"]


class FakeGcs:
    """In-memory HNS buckets: folders for every parent prefix, recursive delete as an operation done on 2nd poll."""

    def __init__(self, lost_on_delete=None):
        self.buckets, self.ops, self.calls, self.lost = {}, {}, [], lost_on_delete

    def __call__(self, method, url, body, ctype):
        u = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(u.query)
        path = u.path.split("/storage/v1/")[-1]
        parts = [urllib.parse.unquote(x) for x in path.split("/")]
        self.calls.append((method, parts[2:4] if len(parts) > 2 else parts))
        if method == "POST" and parts == ["b"]:
            b = json.loads(body)
            assert b["hierarchicalNamespace"] == {"enabled": True}
            assert b["iamConfiguration"]["uniformBucketLevelAccess"]["enabled"] is True
            self.buckets[b["name"]] = {"objects": {}, "folders": set()}
            return 200, json.dumps({"name": b["name"]}).encode()
        if method == "GET" and parts == ["b"]:
            items = [{"name": n} for n in self.buckets if n.startswith(qs["prefix"][0])]
            return 200, json.dumps({"items": items}).encode()
        bk = self.buckets.get(parts[1])
        if bk is None:
            return 404, b'{"error":{"message":"bucket not found"}}'
        if "/upload/" in u.path:
            name = qs["name"][0]
            bk["objects"][name] = body
            bk["folders"].update(rf.folders_of([name]))
            return 200, b"{}"
        if parts[2:] == ["o"] and method == "GET":
            items = [{"name": n, "size": str(len(d)), "md5Hash": rf.md5_b64(d)} for n, d in bk["objects"].items()]
            return 200, json.dumps({"items": items}).encode()
        if parts[2:] == ["folders"] and method == "GET":
            return 200, json.dumps({"items": [{"name": f} for f in sorted(bk["folders"])]}).encode()
        if len(parts) == 5 and parts[2] == "folders" and parts[4] == "deleteRecursive" and method == "POST":
            folder = parts[3]
            if folder not in bk["folders"]:
                return 404, b'{"error":{"message":"folder not found"}}'
            for n in [n for n in bk["objects"] if n.startswith(folder) and n != self.lost]:
                del bk["objects"][n]
            bk["folders"] = {f for f in bk["folders"] if not f.startswith(folder)}
            if self.lost and self.lost.startswith(folder):
                bk["folders"].update(rf.folders_of([self.lost]))
            op = f"op{len(self.ops)}"
            self.ops[op] = 0
            return 200, json.dumps({"name": f"projects/_/buckets/{parts[1]}/operations/{op}", "done": False}).encode()
        if len(parts) == 4 and parts[2] == "operations" and method == "GET":
            self.ops[parts[3]] += 1
            return 200, json.dumps({"name": parts[3], "done": self.ops[parts[3]] >= 2}).encode()
        if len(parts) == 4 and parts[2] == "o" and method == "DELETE":
            bk["objects"].pop(parts[3], None)
            return 204, b""
        if len(parts) == 2 and method == "DELETE":
            if bk["objects"] or bk["folders"]:
                return 409, b'{"error":{"message":"bucket not empty"}}'
            del self.buckets[parts[1]]
            return 204, b""
        return 400, json.dumps({"error": {"message": f"unexpected {method} {path}"}}).encode()


def test_cloud_run_against_fake(capsys):
    fake = FakeGcs()
    fake.buckets["cmf-d62-leftover"] = {"objects": {"pos/x/y.csv": b"1"}, "folders": {"pos/", "pos/x/"}}
    g = rf.Gcs("demo-project", transport=fake, sleep=lambda s: None)
    assert rf.run_cloud(g, "us-central1", bucket="cmf-d62-test") == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "3 deleteRecursive calls" in out and "would take 24" in out
    assert fake.buckets == {}                          # the run's bucket and the leftover are both gone
    recursive = [c for c in fake.calls if c[0] == "POST" and len(c[1]) == 2 and c[1][0] == "folders"]
    assert len(recursive) == 3 + 1 + 1                 # 3 expired days + pos/ at teardown + the leftover's pos/
    assert "demo-project" not in out


def test_cloud_run_catches_a_survivor(capsys):
    fake = FakeGcs(lost_on_delete="pos/date=2026-11-29/_SUCCESS")
    g = rf.Gcs("demo-project", transport=fake, sleep=lambda s: None)
    assert rf.run_cloud(g, "us-central1", bucket="cmf-d62-test") == 1
    out = capsys.readouterr().out
    assert "::error" in out and "should be gone" in out and "cmf-d62-test" not in out


def test_redact(monkeypatch):
    monkeypatch.setenv("GCP_PROJECT_ID", "my-proj-123")
    assert rf.redact("gs://cmf-d62-abc123/x in my-proj-123 by sa@x.iam.gserviceaccount.com") == \
        "gs://<bucket>/x in <project> by <account>"
