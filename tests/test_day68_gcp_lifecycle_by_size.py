"""Day 68 Google Cloud: the size-based lifecycle plan is current in result.json and lifecycle.json, size conditions
are strict and combine as a range, and the cloud runner sets and checks the rules against a fake Cloud Storage JSON
API (rules stored unchanged, documented limits refused, bucket removed). No credentials."""
import base64
import hashlib
import importlib.util
import json
import urllib.parse
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-68-landing-lifecycle-by-size"
spec = importlib.util.spec_from_file_location("day68_lifecycle", FEATURE / "lifecycle_by_size.py")
lc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lc)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_and_lifecycle_json_are_current():
    assert {k: v for k, v in RESULT.items() if k != "engine"} == json.loads(json.dumps(lc.summarise()))
    assert json.loads((FEATURE / "lifecycle.json").read_text()) == {"rule": lc.RULES}


def test_size_conditions_are_strict_and_combine():
    below = {"sizeBelowBytes": 64}
    assert lc.matches(below, "x", 63) and not lc.matches(below, "x", 64)
    rng = {"sizeAboveBytes": 16384, "sizeBelowBytes": 262144}
    assert [lc.matches(rng, "x", s) for s in (16384, 16385, 262143, 262144)] == [False, True, True, False]
    assert lc.matches(rng, "x", 1, sizes=False)


def test_plan_headlines():
    assert RESULT["objects"] == 21
    assert [r["matched"] for r in RESULT["rules"]] == [2, 2, 2]
    assert [r["age_only_would_match"] for r in RESULT["rules"]] == [9, 5, 7]
    assert RESULT["age_only_good_scans_deleted"] == 6 and RESULT["small_transitions_avoided"] == 8
    assert len(RESULT["boundary_objects_kept"]) == 4
    assert lc.files()["scans/2026-12-07/chi03.csv"] == b""


class FakeGcs:
    def __init__(self, enforce_limits=True, drop_size=False):
        self.buckets, self.enforce, self.drop = {}, enforce_limits, drop_size

    def __call__(self, method, url, body, ctype):
        u = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(u.query)
        parts = [urllib.parse.unquote(x) for x in u.path.split("/storage/v1/")[-1].split("/")]
        if method == "POST" and parts == ["b"]:
            b = json.loads(body)
            self.buckets[b["name"]] = {"objects": {}, "lifecycle": None}
            return 200, json.dumps({"name": b["name"]}).encode()
        if method == "GET" and parts == ["b"]:
            items = [{"name": n} for n in self.buckets if n.startswith(qs["prefix"][0])]
            return 200, json.dumps({"items": items}).encode()
        bk = self.buckets.get(parts[1])
        if bk is None:
            return 404, b'{"error":{"message":"bucket not found"}}'
        if "/upload/" in u.path:
            bk["objects"][qs["name"][0]] = body
            return 200, b"{}"
        if len(parts) == 2 and method == "PATCH":
            rules = json.loads(body)["lifecycle"]["rule"]
            for r in rules:
                c = r["condition"]
                if self.enforce and (r["action"]["type"] == "AbortIncompleteMultipartUpload" and "sizeAboveBytes" in c
                                     or int(c.get("sizeAboveBytes", 0)) > lc.TIB5):
                    return 400, b'{"error":{"message":"Invalid argument."}}'
            stored = json.loads(json.dumps(rules))
            for r in stored:                       # the real API returns int64-ish values as strings
                for k in ("sizeAboveBytes", "sizeBelowBytes"):
                    if k in r["condition"]:
                        if self.drop:
                            del r["condition"][k]
                        else:
                            r["condition"][k] = str(r["condition"][k])
            bk["lifecycle"] = stored
            return 200, json.dumps({"lifecycle": {"rule": stored}}).encode()
        if len(parts) == 2 and method == "GET":
            return 200, json.dumps({"lifecycle": {"rule": bk["lifecycle"]}} if bk["lifecycle"] else {}).encode()
        if parts[2:] == ["o"] and method == "GET":
            items = [{"name": n, "size": str(len(d)), "storageClass": "STANDARD",
                      "md5Hash": base64.b64encode(hashlib.md5(d).digest()).decode()} for n, d in bk["objects"].items()]
            return 200, json.dumps({"items": items}).encode()
        if len(parts) == 4 and parts[2] == "o" and method == "DELETE":
            bk["objects"].pop(parts[3], None)
            return 204, b""
        if len(parts) == 2 and method == "DELETE":
            if bk["objects"]:
                return 409, b'{"error":{"message":"bucket not empty"}}'
            del self.buckets[parts[1]]
            return 204, b""
        return 400, b'{"error":{"message":"unexpected"}}'


def test_cloud_run_against_fake(capsys):
    fake = FakeGcs()
    fake.buckets["cmf-d68-leftover"] = {"objects": {"scans/x.csv": b"1"}, "lifecycle": None}
    assert lc.run_cloud(lc.Gcs("demo-project", transport=fake), "us-central1", bucket="cmf-d68-test") == 0
    out = capsys.readouterr().out
    assert "::notice" in out and "::error" not in out and "::warning" not in out
    assert "age-only would delete all 9" in out and "refused: True; above 5 TiB refused: True" in out
    assert fake.buckets == {} and "demo-project" not in out and "cmf-d68-test" not in out


def test_cloud_run_warns_when_limits_not_enforced(capsys):
    assert lc.run_cloud(lc.Gcs("p", transport=FakeGcs(enforce_limits=False)), "us-central1", bucket="cmf-d68-t") == 0
    assert capsys.readouterr().out.count("::warning") == 2


def test_cloud_run_fails_when_size_conditions_dropped(capsys):
    fake = FakeGcs(drop_size=True)
    assert lc.run_cloud(lc.Gcs("p", transport=fake), "us-central1", bucket="cmf-d68-t") == 1
    assert "not stored as sent" in capsys.readouterr().out and fake.buckets == {}
