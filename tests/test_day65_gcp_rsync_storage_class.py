"""Day 65 Google Cloud: the archive plan is current in result.json, the closed-day files are valid CSVs, and the cloud
runner archives into Nearline with `gcloud storage rsync --storage-class` against a fake gcloud that models rsync
(copies new or changed files, skips unchanged ones, writes the bucket default class without the flag). No credentials."""
import csv
import importlib.util
import io
import json
import re
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-65-closed-days-nearline-rsync"
spec = importlib.util.spec_from_file_location("day65_archive", FEATURE / "archive_sync.py")
az = importlib.util.module_from_spec(spec)
spec.loader.exec_module(az)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_json_is_current():
    assert {k: v for k, v in RESULT.items() if k != "engine"} == json.loads(json.dumps(az.summarise()))


def test_plan_headlines():
    assert RESULT["archive_objects"] == 15 and RESULT["night1"]["files_copied"] == 12
    assert RESULT["night2"] == {"closed_days": ["2026-12-05"], "files_copied": 3, "files_skipped": 12}
    assert RESULT["old_way"]["rewrites_needed"] == 12 and RESULT["new_way"]["rewrites_needed"] == 0
    assert RESULT["pos_rows"] == 15 * len(az.SKUS)


def test_closed_day_files_are_valid_csv():
    for name, data in az.plan()["all"].items():
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        assert len(rows) == len(az.SKUS), name
        assert all(name == az.rel(r["day"], r["store"]) for r in rows)
        assert all(abs(float(r["sales"]) - int(r["qty"]) * p) < 0.006 for r, (_, _, p) in zip(rows, az.SKUS))


class FakeGcloud:
    def __init__(self, version="595.0.0", has_flag=True, ignore_flag=False, rewrite_all=False):
        self.version, self.flag, self.ignore, self.rewrite_all = version, has_flag, ignore_flag, rewrite_all
        self.buckets, self.calls, self.gen = {"cmf-d65-stale00000000": {}}, [], 1700000000000000

    def __call__(self, args):
        self.calls.append(args)
        if args == ["version"]:
            return f"Google Cloud SDK {self.version}\nbq 2.1.32\n"
        if args == ["storage", "rsync", "--help"]:
            return "  [--recursive] " + ("[--storage-class=STORAGE_CLASS] " if self.flag else "")
        if args == ["storage", "ls"]:
            return "".join(f"gs://{b}/\n" for b in self.buckets) + "gs://someone-elses/\n"
        if args[:3] == ["storage", "buckets", "create"]:
            name = args[3][5:]
            assert "--soft-delete-duration=0" in args and "--default-storage-class=STANDARD" in args
            self.buckets[name] = {}
            return ""
        if args[:2] == ["storage", "rsync"]:
            src, dst = Path(args[2]), args[3][5:]
            assert "--recursive" in args
            bucket, prefix = dst.split("/", 1)
            cls = next((a.split("=", 1)[1] for a in args if a.startswith("--storage-class=")), None)
            if cls and not self.flag:
                raise az.GcloudError("unrecognized arguments: --storage-class")
            objs = self.buckets[bucket]
            for f in sorted(p for p in src.rglob("*") if p.is_file()):
                key, data = f"{prefix}/{f.relative_to(src).as_posix()}", f.read_bytes()
                cur = objs.get(key)
                if cur and cur["md5Hash"] == az.md5_b64(data) and not self.rewrite_all:
                    continue
                self.gen += 1
                objs[key] = {"name": key, "size": str(len(data)), "md5Hash": az.md5_b64(data),
                             "generation": str(self.gen),
                             "storageClass": (cls if cls and not self.ignore else "STANDARD")}
            return ""
        if args[:3] == ["storage", "objects", "list"]:
            m = re.fullmatch(r"gs://([^/]+)/(.+)/\*\*", args[3])
            b, pre = m.groups()
            return json.dumps([o for k, o in sorted(self.buckets[b].items()) if k.startswith(pre + "/")])
        if args[:3] == ["storage", "rm", "-r"]:
            self.buckets.pop(args[3][5:].rstrip("/"), None)
            return ""
        raise AssertionError(f"unexpected gcloud {args}")


def test_cloud_run_passes_and_cleans_up(capsys):
    g = FakeGcloud()
    assert az.run_cloud(g, "us-central1") == 0
    out = capsys.readouterr().out
    assert "::notice title=Google Cloud day 65::" in out and "night 2 copied 3 and skipped 12" in out
    assert g.buckets == {}                                    # stale and new bucket both gone
    rsyncs = [c for c in g.calls if c[:2] == ["storage", "rsync"] and c[2] != "--help"]
    assert len(rsyncs) == 3 and sum("--storage-class=NEARLINE" in c for c in rsyncs) == 2


def test_fails_if_the_flag_is_ignored(capsys):
    assert az.run_cloud(FakeGcloud(ignore_flag=True)) == 1
    assert "not NEARLINE" in capsys.readouterr().out


def test_fails_if_unchanged_files_are_rewritten(capsys):
    assert az.run_cloud(FakeGcloud(rewrite_all=True)) == 1
    assert "rewrote 12 unchanged" in capsys.readouterr().out


def test_old_cli_skips_with_a_warning(capsys):
    g = FakeGcloud(version="594.0.1", has_flag=False)
    assert az.run_cloud(g) == 0
    out = capsys.readouterr().out
    assert "::warning" in out and "594.0.1" in out
    assert not any(c[:3] == ["storage", "buckets", "create"] for c in g.calls)


def test_redaction():
    t = az.redact("bucket cmf-d65-abc123 in proj 123456789 user a.b@example.com\nnext")
    assert "cmf-d65-abc" not in t and "123456789" not in t and "@" not in t and "\n" not in t
