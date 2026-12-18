"""Day 73 (Databricks): one restock-planning job, three triggers (Lakeflow Jobs multiple triggers, GA 2026-12-07).

  python restock_triggers.py              # local: simulate one store day, check the rules, write result.json
  python restock_triggers.py --databricks # cloud (GitHub Actions): same scenario against the Jobs 2.2 REST API

The restock planner used to have one schedule (05:30 every morning), so a supplier manifest that landed at 09:40 waited
almost 20 hours for a plan. With the `triggers` array the same job keeps the morning plan, adds a file arrival trigger
on the supplier-drop volume and a 4-hourly top-up, and each trigger passes its own `source` job parameter.

Local: a minute-by-minute simulation of one store day (which trigger starts which run, per the documented rules:
any active trigger starts a run, file arrival waits for a quiet period and a minimum gap) and a model of the
documented API rules (at most five triggers, exactly one type per trigger, no legacy schedule/trigger/continuous
next to `triggers`, continuous alone, an update replaces the whole array).

Cloud: no compute. Creates a scratch schema + volume, a job with the three triggers **all PAUSED** (so nothing ever
runs), reads it back, replaces the array with two triggers, sends three invalid specs that must be refused, and
deletes everything. Every outcome must equal the local model. The hostname and IDs are never printed.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA, VOLUME = "cmf_day73", "supplier_drops"
FOLDER = "/Shared/cmf-day73"
JOB_NAME = "cloud-microfeatures day 73 restock planner"
ENV = {"environment_key": "serverless_v6", "spec": {"environment_version": "6"}}
MAX_TRIGGERS = 5
TYPES = ("periodic", "schedule", "continuous", "file_arrival", "table_update", "model", "job_completion")
LEGACY = ("schedule", "trigger", "continuous")

# ---------------------------------------------------------------- the job ----------------------------------------


def triggers(catalog: str, pause: str | None = "PAUSED") -> list[dict]:
    """The planner's three triggers. In the cloud they are all PAUSED, so the job never runs."""
    t = [
        {"file_arrival": {"url": f"/Volumes/{catalog}/{SCHEMA}/{VOLUME}/",
                          "min_time_between_triggers_seconds": 300, "wait_after_last_change_seconds": 120},
         "overrides": {"job_parameters": {"source": "supplier_drop"}}},
        {"schedule": {"quartz_cron_expression": "0 30 5 * * ?", "timezone_id": "America/Chicago"},
         "overrides": {"job_parameters": {"source": "morning_plan"}}},
        {"periodic": {"interval": 4, "unit": "HOURS"},
         "overrides": {"job_parameters": {"source": "intraday_topup"}}},
    ]
    if pause:
        for x in t:
            x["pause_status"] = pause
    return t


def job_settings(catalog: str, trig: list[dict]) -> dict:
    return {"name": JOB_NAME, "max_concurrent_runs": 1, "queue": {"enabled": True},
            "tags": {"project": "cloud-microfeatures", "day": "73"},
            "parameters": [{"name": "source", "default": "manual"}],
            "tasks": [{"task_key": "plan", "environment_key": ENV["environment_key"],
                       "spark_python_task": {"python_file": f"/Workspace{FOLDER}/restock_plan.py",
                                             "source": "WORKSPACE",
                                             "parameters": ["--source", "{{job.parameters.source}}"]}}],
            "environments": [ENV], "triggers": trig}


def trigger_type(t: dict) -> list[str]:
    return [k for k in TYPES if k in t]


def validate(settings: dict) -> list[str]:
    """The documented rules for JobSettings.triggers. Empty list = accepted."""
    trig = settings.get("triggers")
    if trig is None:
        return []
    errors = []
    if len(trig) > MAX_TRIGGERS:
        errors.append(f"{len(trig)} triggers, at most {MAX_TRIGGERS}")
    if any(k in settings for k in LEGACY):
        errors.append("triggers set together with a legacy schedule/trigger/continuous field")
    kinds = [trigger_type(t) for t in trig]
    if any(len(k) != 1 for k in kinds):
        errors.append("each trigger needs exactly one type")
    if any(k == ["continuous"] for k in kinds) and len(trig) > 1:
        errors.append("a continuous trigger cannot be combined with other triggers")
    return errors


INVALID = {
    "six triggers": lambda c: job_settings(c, (triggers(c) + triggers(c))[:6]),
    "triggers next to a legacy schedule": lambda c: {
        **job_settings(c, triggers(c)),
        "schedule": {"quartz_cron_expression": "0 0 6 * * ?", "timezone_id": "UTC", "pause_status": "PAUSED"}},
    "continuous next to periodic": lambda c: job_settings(
        c, [{"continuous": {}, "pause_status": "PAUSED"}, triggers(c)[2]]),
}

# ---------------------------------------------------------------- one store day ----------------------------------

# supplier manifests landing in the volume (minutes after midnight, America/Chicago)
MANIFESTS = {"04:10": "dc_truck_17.csv", "04:12": "dc_truck_17_lines.csv", "04:13": "dc_truck_17_temps.csv",
             "09:40": "dsd_bakery.csv", "15:05": "dsd_dairy.csv", "15:06": "dsd_dairy_lines.csv"}


def _m(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def simulate(trig: list[dict], minutes: int = 24 * 60) -> list[dict]:
    """Which trigger starts a run when, over one day. Periodic triggers count from midnight (when the job is created)."""
    arrivals = sorted(_m(t) for t in MANIFESTS)
    runs = []
    for t in trig:
        if t.get("pause_status") == "PAUSED":
            continue
        src = t["overrides"]["job_parameters"]["source"]
        if "schedule" in t:
            sec, mi, hr = t["schedule"]["quartz_cron_expression"].split()[:3]
            runs.append((int(hr) * 60 + int(mi), src))
        elif "periodic" in t:
            step = t["periodic"]["interval"] * {"MINUTES": 1, "HOURS": 60, "DAYS": 1440}[t["periodic"]["unit"]]
            runs += [(m, src) for m in range(0, minutes, step)]
        elif "file_arrival" in t:
            quiet = t["file_arrival"]["wait_after_last_change_seconds"] // 60
            gap = t["file_arrival"]["min_time_between_triggers_seconds"] // 60
            last_fire, pending = None, []
            for minute in range(minutes):
                pending += [a for a in arrivals if a == minute]
                if pending and minute - pending[-1] >= quiet and (last_fire is None or minute - last_fire >= gap):
                    runs.append((minute, src))
                    last_fire, pending = minute, []
    return [{"at": _hhmm(m), "source": s} for m, s in sorted(runs)]


def wait_for_plan(runs: list[dict]) -> dict:
    """Minutes from each manifest to the first run after it (next morning's 05:30 if none that day)."""
    starts = [_m(r["at"]) for r in runs]
    out = {}
    for t in MANIFESTS:
        a = _m(t)
        nxt = [s for s in starts if s >= a]
        out[t] = (nxt[0] if nxt else 24 * 60 + 5 * 60 + 30) - a
    return out


def plan(catalog: str = "workspace") -> dict:
    multi = simulate(triggers(catalog, pause=None))
    single = simulate([t for t in triggers(catalog, pause=None) if "schedule" in t])
    w_multi, w_single = wait_for_plan(multi), wait_for_plan(single)
    by_source = {}
    for r in multi:
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1
    return {"runs": multi, "runs_by_source": by_source,
            "wait_minutes": {t: {"one_schedule": w_single[t], "three_triggers": w_multi[t]} for t in MANIFESTS},
            "worst_wait_minutes": {"one_schedule": max(w_single.values()), "three_triggers": max(w_multi.values())}}

# ---------------------------------------------------------------- the API scenario -------------------------------


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(f"{status} {code}")
        self.status, self.code, self.message = status, code, message


def subset(sent, got) -> bool:
    """Everything that was sent comes back (the server may add defaults)."""
    if isinstance(sent, dict):
        return isinstance(got, dict) and all(k in got and subset(v, got[k]) for k, v in sent.items())
    if isinstance(sent, list):
        return isinstance(got, list) and len(sent) == len(got) and all(subset(a, b) for a, b in zip(sent, got))
    return sent == got


def same_triggers(sent: list[dict], got: list[dict]) -> bool:
    key = lambda t: (trigger_type(t) or ["?"])[0]  # noqa: E731
    return len(sent) == len(got) and subset(sorted(sent, key=key), sorted(got, key=key))


def scenario(api, catalog: str) -> dict:
    """api(method, path, body) -> dict, raising ApiError. Returns the outcome of each step."""
    steps, job_id = [], None
    try:
        first = job_settings(catalog, triggers(catalog))
        job_id = api("POST", "/api/2.2/jobs/create", first)["job_id"]
        got = api("GET", f"/api/2.2/jobs/get?job_id={job_id}")["settings"].get("triggers", [])
        steps.append({"step": "create the planner with 3 paused triggers", "outcome": "accepted",
                      "triggers": len(got), "types": sorted(trigger_type(t)[0] for t in got),
                      "all_paused": all(t.get("pause_status") == "PAUSED" for t in got),
                      "sources": sorted(t.get("overrides", {}).get("job_parameters", {}).get("source") for t in got),
                      "same_as_sent": same_triggers(first["triggers"], got)})
        two = [t for t in triggers(catalog) if "periodic" not in t]
        api("POST", "/api/2.2/jobs/update", {"job_id": job_id, "new_settings": {"triggers": two}})
        got = api("GET", f"/api/2.2/jobs/get?job_id={job_id}")["settings"].get("triggers", [])
        steps.append({"step": "update with 2 triggers (drop the periodic one)", "outcome": "accepted",
                      "triggers": len(got), "types": sorted(trigger_type(t)[0] for t in got),
                      "same_as_sent": same_triggers(two, got)})
        for name, make in INVALID.items():
            try:
                stray = api("POST", "/api/2.2/jobs/create", make(catalog)).get("job_id")
                if stray:
                    api("POST", "/api/2.2/jobs/delete", {"job_id": stray})
                steps.append({"step": name, "outcome": "accepted"})
            except ApiError as e:
                if e.status != 400:
                    raise
                steps.append({"step": name, "outcome": "refused (400)"})
    finally:
        if job_id is not None:
            api("POST", "/api/2.2/jobs/delete", {"job_id": job_id})
            steps.append({"step": "delete the job", "outcome": "deleted"})
    return {"steps": steps}


class LocalJobs:
    """In-memory Jobs API that enforces the documented rules (and is the fake server in the tests)."""

    def __init__(self):
        self.jobs, self.n, self.calls = {}, 0, []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path.split("?")[0]))
        if path == "/api/2.2/jobs/create":
            errs = validate(body)
            if errs:
                raise ApiError(400, "INVALID_PARAMETER_VALUE", "; ".join(errs))
            self.n += 1
            self.jobs[self.n] = copy.deepcopy(body)
            return {"job_id": self.n}
        if path.startswith("/api/2.2/jobs/get"):
            jid = int(path.split("job_id=")[1])
            s = copy.deepcopy(self.jobs[jid])
            for t in s.get("triggers", []):
                t.setdefault("pause_status", "UNPAUSED")
            return {"job_id": jid, "settings": s}
        if path == "/api/2.2/jobs/update":
            new = {**self.jobs[body["job_id"]], **body["new_settings"]}  # top-level fields replace: the whole array
            errs = validate(new)
            if errs:
                raise ApiError(400, "INVALID_PARAMETER_VALUE", "; ".join(errs))
            self.jobs[body["job_id"]] = new
            return {}
        if path == "/api/2.2/jobs/delete":
            self.jobs.pop(body["job_id"], None)
            return {}
        raise ApiError(404, "ENDPOINT_NOT_FOUND", path)

# ---------------------------------------------------------------- cloud plumbing ---------------------------------


def rest(method: str, path: str, body: dict | None = None, ok=(200,)) -> dict:
    host = os.environ["DATABRICKS_HOST"].rstrip("/").removeprefix("https://")
    req = urllib.request.Request(f"https://{host}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {os.environ['DATABRICKS_TOKEN']}",
                                          "Content-Type": "application/json"})
    try:
        r = urllib.request.urlopen(req, timeout=60)
        status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    if status not in ok:
        code, msg = "", ""
        try:
            err = json.loads(raw)
            code, msg = str(err.get("error_code", "")), str(err.get("message", ""))
        except ValueError:
            pass
        raise ApiError(status, code, msg)
    try:
        return json.loads(raw) if raw and raw.strip() else {}
    except ValueError:
        return {}


def safe(msg: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").rstrip("/").removeprefix("https://")
    if host:
        msg = msg.replace(host, "<workspace>")
    msg = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+", "<user>", msg)
    return re.sub(r"\d{6,}", "<number>", msg).replace("\n", " ")[:300]


def delete_leftovers():
    """Jobs an interrupted earlier run left behind (same name)."""
    for _ in range(5):
        page = rest("GET", "/api/2.2/jobs/list?" + urllib.parse.urlencode({"name": JOB_NAME, "limit": 25}))
        ids = [j["job_id"] for j in page.get("jobs", [])]
        if not ids:
            return
        for jid in ids:
            rest("POST", "/api/2.2/jobs/delete", {"job_id": jid})


def run_databricks() -> dict | None:
    catalog = rest("GET", "/api/2.1/unity-catalog/current-metastore-assignment").get("default_catalog_name") \
        or "workspace"
    full = f"{catalog}.{SCHEMA}"
    rest("DELETE", f"/api/2.1/unity-catalog/schemas/{full}?force=true", ok=(200, 204, 404))
    try:
        rest("POST", "/api/2.1/unity-catalog/schemas", {"name": SCHEMA, "catalog_name": catalog,
                                                        "comment": "cloud-microfeatures day 73 scratch"})
        rest("POST", "/api/2.1/unity-catalog/volumes", {"catalog_name": catalog, "schema_name": SCHEMA,
                                                        "name": VOLUME, "volume_type": "MANAGED"})
        try:  # the task's script (never runs: every trigger is paused)
            rest("POST", "/api/2.0/workspace/mkdirs", {"path": FOLDER})
            rest("POST", "/api/2.0/workspace/import", {
                "path": f"{FOLDER}/restock_plan.py", "format": "AUTO", "overwrite": True,
                "content": base64.b64encode((HERE / "restock_plan.py").read_bytes()).decode()})
        except ApiError as e:
            print(f"::warning title=Databricks day 73::task script upload refused ({e.status} {e.code}); "
                  "the job is created anyway (it never runs)")
        delete_leftovers()
        return scenario(rest, catalog)
    finally:
        for method, path, body in (
                ("DELETE", f"/api/2.1/unity-catalog/schemas/{full}?force=true", None),
                ("POST", "/api/2.0/workspace/delete", {"path": FOLDER, "recursive": True})):
            try:
                rest(method, path, body, ok=(200, 204, 404))
            except ApiError as e:
                print(f"::warning title=Databricks day 73 cleanup::{method} returned {e.status} {e.code}")


def summarise(p: dict, local: dict) -> dict:
    return {"engine": "Minute-by-minute trigger simulation + in-memory model of the documented Jobs API rules "
                      "(local) / Jobs 2.2 REST API with every trigger paused (cloud)",
            "manifests": len(MANIFESTS), **p, "api_steps": local["steps"]}


def main(argv) -> int:
    local = scenario(LocalJobs(), "workspace")
    if "--databricks" not in argv:
        out = summarise(plan(), local)
        (HERE / "result.json").write_text(json.dumps(out, indent=2) + "\n")
        print(json.dumps({"runs_by_source": out["runs_by_source"], "worst_wait_minutes": out["worst_wait_minutes"]}))
        return 0
    try:
        cloud = run_databricks()
    except ApiError as e:
        text = f"{e.status} {e.code}: {safe(e.message)}"
        if e.status in (401, 403, 501) or e.code in ("FEATURE_DISABLED", "PERMISSION_DENIED", "NOT_IMPLEMENTED") \
                or "multiple triggers" in e.message.lower() or "preview" in e.message.lower():
            print(f"::warning title=Databricks day 73::the workspace refused a step ({text}); verified locally only")
            return 0
        print(f"::error title=Databricks day 73 failed::{text}")
        return 1
    diff = [(c, l) for c, l in zip(cloud["steps"], local["steps"]) if c != l]
    if diff or len(cloud["steps"]) != len(local["steps"]):
        print(f"::error title=Databricks day 73 differs from local::{safe(json.dumps(diff or cloud['steps']))[:700]}")
        return 1
    print("::notice title=Databricks day 73: one job, three triggers::file arrival + 05:30 schedule + every 4 h, "
          "all paused, each with its own source parameter, came back as sent; an update with 2 triggers replaced the "
          "array; 6 triggers, triggers + legacy schedule and continuous + periodic were refused (400) = local")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
