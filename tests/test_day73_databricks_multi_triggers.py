"""Day 73 Databricks: one restock job with three triggers (multiple triggers for Lakeflow Jobs). The store-day
simulation, the documented API rules, result.json, and the cloud flow against a fake Jobs/UC server (pass, a diff,
a refused preview). No credentials."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-73-restock-multi-triggers"
spec = importlib.util.spec_from_file_location("restock73", FEATURE / "restock_triggers.py")
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)


def test_result_is_current():
    saved = json.loads((FEATURE / "result.json").read_text())
    local = rt.scenario(rt.LocalJobs(), "workspace")
    assert saved == json.loads(json.dumps(rt.summarise(rt.plan(), local)))


def test_store_day():
    p = rt.plan()
    assert p["runs_by_source"] == {"intraday_topup": 6, "supplier_drop": 3, "morning_plan": 1}
    assert [r["at"] for r in p["runs"] if r["source"] == "supplier_drop"] == ["04:15", "09:42", "15:08"]
    assert p["worst_wait_minutes"] == {"one_schedule": 1190, "three_triggers": 5}


def test_paused_triggers_never_fire():
    assert rt.simulate(rt.triggers("workspace")) == []


def test_rules():
    c = "workspace"
    assert rt.validate(rt.job_settings(c, rt.triggers(c))) == []
    for name, make in rt.INVALID.items():
        assert rt.validate(make(c)), name
    assert rt.validate(rt.job_settings(c, [{"periodic": {"interval": 1, "unit": "HOURS"},
                                            "schedule": {"quartz_cron_expression": "0 0 1 * * ?",
                                                         "timezone_id": "UTC"}}]))


def test_scenario_steps():
    s = rt.scenario(rt.LocalJobs(), "main")["steps"]
    assert s[0]["triggers"] == 3 and s[0]["all_paused"] and s[0]["same_as_sent"]
    assert s[0]["sources"] == ["intraday_topup", "morning_plan", "supplier_drop"]
    assert s[1]["triggers"] == 2 and s[1]["types"] == ["file_arrival", "schedule"] and s[1]["same_as_sent"]
    assert [x["outcome"] for x in s[2:5]] == ["refused (400)"] * 3
    assert s[-1] == {"step": "delete the job", "outcome": "deleted"}


def test_subset_allows_server_defaults():
    assert rt.subset({"a": 1}, {"a": 1, "b": 2})
    assert not rt.subset({"a": 1}, {"a": 2})
    assert not rt.subset([1], [1, 2])


class FakeWorkspace:
    def __init__(self, jobs, refuse_triggers=False):
        self.jobs, self.refuse, self.uc = jobs, refuse_triggers, []

    def __call__(self, method, path, body=None, ok=(200,)):
        if path.startswith("/api/2.2/jobs/list"):
            return {}
        if path.startswith("/api/2.2/jobs"):
            if self.refuse and path.endswith("create"):
                raise rt.ApiError(400, "INVALID_PARAMETER_VALUE", "Multiple Triggers is not enabled (preview)")
            return self.jobs(method, path, body)
        if "metastore-assignment" in path:
            return {"default_catalog_name": "main"}
        self.uc.append((method, path.split("?")[0]))
        return {}


def test_cloud_flow(monkeypatch, capsys):
    jobs = rt.LocalJobs()
    fake = FakeWorkspace(jobs)
    monkeypatch.setattr(rt, "rest", fake)
    assert rt.main(["x", "--databricks"]) == 0
    assert "::notice" in capsys.readouterr().out
    assert jobs.jobs == {}  # job deleted
    assert ("DELETE", "/api/2.1/unity-catalog/schemas/main.cmf_day73") in fake.uc


def test_cloud_diff_is_an_error(monkeypatch, capsys):
    class Lenient(rt.LocalJobs):
        def __call__(self, method, path, body=None):
            if path == "/api/2.2/jobs/create":
                self.n += 1
                self.jobs[self.n] = body
                return {"job_id": self.n}
            return super().__call__(method, path, body)
    monkeypatch.setattr(rt, "rest", FakeWorkspace(Lenient()))
    assert rt.main(["x", "--databricks"]) == 1
    assert "differs from local" in capsys.readouterr().out


def test_refused_preview_warns(monkeypatch, capsys):
    monkeypatch.setattr(rt, "rest", FakeWorkspace(rt.LocalJobs(), refuse_triggers=True))
    assert rt.main(["x", "--databricks"]) == 0
    assert "::warning" in capsys.readouterr().out
