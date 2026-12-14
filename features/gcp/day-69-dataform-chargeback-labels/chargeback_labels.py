"""Day 69 Google Cloud: chargeback labels on every BigQuery job of a Dataform pipeline.

Local (no credentials): reads the Dataform project in ./dataform, works out the job labels each action's BigQuery jobs
must carry (project defaultJobLabels merged with the action's jobLabels; built-in assertions inherit their table's
labels), runs the same SQL in DuckDB, and writes result.json.

Cloud helpers (used by cloud.sh after `dataform run`):
  --check-compiled compiled.json   the real Dataform CLI's compiled labels equal the local plan
  --check-jobs jobs.json           labels on the jobs in INFORMATION_SCHEMA.JOBS_BY_USER equal the plan
  --check-rows TABLE out.json      BigQuery rows of a model equal the DuckDB rows
Results are GitHub annotations; nothing identifying (project, job IDs) is printed.
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE / "dataform"
RUN_LABEL = "run_id"            # added per cloud run with `dataform run --job-labels run_id=<dataset>`
SYSTEM_PREFIXES = ("dataform_", "dataform-", "goog-", "gcp-")
LABEL_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
VALUE_RE = re.compile(r"^[a-z0-9_-]{0,63}$")


def settings():
    """The flat workflow_settings.yaml used here: scalars plus one nested map (defaultJobLabels)."""
    out, section = {}, None
    for raw in (PROJECT / "workflow_settings.yaml").read_text().splitlines():
        line = raw.split(" #")[0].rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, _, value = line.strip().partition(":")
        value = value.strip().strip('"')
        if raw.startswith(" ") and section:
            out[section][key] = value
        elif value:
            out[key], section = value, None
        else:
            out[key], section = {}, key
    return out


def sqlx(name):
    """(config dict, SQL body) of definitions/<name>.sqlx; config blocks here are written as JSON."""
    text = (PROJECT / "definitions" / f"{name}.sqlx").read_text()
    start = text.index("{")
    depth = 0
    for i, ch in enumerate(text[start:], start):
        depth += {"{": 1, "}": -1}.get(ch, 0)
        if depth == 0:
            return json.loads(text[start:i + 1]), text[i + 1:].strip()
    raise ValueError(name)


def model_names():
    return sorted(p.stem for p in (PROJECT / "definitions").glob("*.sqlx"))


def actions():
    """Every action the run executes with its merged job labels, in Dataform's naming."""
    cfg = settings()
    defaults = cfg["defaultJobLabels"]
    out = []
    for name in model_names():
        conf, _ = sqlx(name)
        labels = {**defaults, **conf.get("jobLabels", {})}
        out.append({"action": name, "kind": conf["type"], "labels": labels})
        a = conf.get("assertions", {})
        prefix = f"{cfg['defaultAssertionDataset']}_{name}_assertions"
        if a.get("uniqueKey"):
            out.append({"action": f"{prefix}_uniqueKey_0", "kind": "assertion", "labels": labels})
        if a.get("nonNull") or a.get("rowConditions"):
            out.append({"action": f"{prefix}_rowConditions", "kind": "assertion", "labels": labels})
    for act in out:
        bad = [k for k, v in act["labels"].items()
               if not LABEL_RE.match(k) or not VALUE_RE.match(v) or k.startswith(SYSTEM_PREFIXES)]
        assert not bad and len(act["labels"]) <= 32, (act["action"], bad)
    return sorted(out, key=lambda a: a["action"])


def label_key(labels):
    return json.dumps(dict(sorted(labels.items())), sort_keys=True)


def expected_label_sets():
    return sorted({label_key(a["labels"]) for a in actions()})


def sql_for(name, ref=lambda n: n):
    return re.sub(r'\$\{ref\("([a-z_]+)"\)\}', lambda m: ref(m.group(1)), sqlx(name)[1])


ORDER = {"basket_lines": "store_id, sale_date, basket_id, item", "store_daily_sales": "store_id, sale_date",
         "aisle_mix": "store_id, aisle_rank", "store_leaderboard": "store_id"}


def run_duckdb():
    import duckdb
    con = duckdb.connect()
    done = set()

    def build(name):
        if name in done:
            return
        for dep in re.findall(r'\$\{ref\("([a-z_]+)"\)\}', sqlx(name)[1]):
            build(dep)
        kind = "VIEW" if sqlx(name)[0]["type"] == "view" else "TABLE"
        con.execute(f"CREATE {kind} {name} AS {sql_for(name)}")
        done.add(name)

    rows = {}
    for name in model_names():
        build(name)
        cur = con.execute(f"SELECT * FROM {name} ORDER BY {ORDER[name]}")
        cols = [d[0] for d in cur.description]
        rows[name] = [{c: (str(v) if c == "sale_date" else v) for c, v in zip(cols, r)} for r in cur.fetchall()]
    # assertions: the uniqueKey and row conditions must hold on the local data too
    assert con.execute("SELECT COUNT(*) FROM (SELECT store_id, sale_date FROM store_daily_sales "
                       "GROUP BY 1, 2 HAVING COUNT(*) > 1)").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM store_daily_sales WHERE NOT (units > 0) OR store_id IS NULL "
                       "OR sale_date IS NULL OR revenue_cents IS NULL").fetchone()[0] == 0
    return rows


def summarise():
    acts = actions()
    rows = run_duckdb()
    by_cc = Counter(a["labels"]["cost_center"] for a in acts)
    lb = rows["store_leaderboard"]
    return {
        "dataform_core": settings()["dataformCoreVersion"],
        "default_job_labels": settings()["defaultJobLabels"],
        "actions": [{"action": a["action"], "kind": a["kind"], "cost_center": a["labels"]["cost_center"],
                     "team": a["labels"].get("team")} for a in acts],
        "actions_by_cost_center": dict(sorted(by_cc.items())),
        "distinct_label_sets": len(expected_label_sets()),
        "basket_lines": len(rows["basket_lines"]),
        "store_daily_sales": rows["store_daily_sales"],
        "aisle_top": [r for r in rows["aisle_mix"] if r["aisle_rank"] == 1],
        "leaderboard": lb,
        "revenue_cents_total": sum(r["revenue_cents"] for r in lb),
    }


def note(title, msg):
    print(f"::notice title={title}::{msg}")


def error(title, msg):
    print(f"::error title={title}::{msg}")
    return 1


def check_compiled(path):
    g = json.loads(Path(path).read_text())
    got = {}
    for kind in ("tables", "assertions", "operations"):
        for t in g.get(kind, []):
            name = t["target"]["name"]
            got[name] = (t.get("actionDescriptor") or {}).get("jobLabels", {})
    want = {a["action"]: a["labels"] for a in actions()}
    if got != want:
        return error("Day 69: compiled labels differ", json.dumps({"want": want, "got": got})[:800])
    note("Day 69: Dataform compile", f"{len(got)} actions, job labels as planned (defaults + overrides, "
                                     f"assertions inherit their table's labels)")
    return 0


def jobs_from_bq(path):
    """bq --format=json rows -> list of (labels dict without run_id/system keys, bytes billed, statement type)."""
    out = []
    for r in json.loads(Path(path).read_text() or "[]"):
        labels = {lab["key"]: lab["value"] for lab in (r.get("labels") or [])}
        labels.pop(RUN_LABEL, None)
        system = sorted(k for k in labels if k.startswith(SYSTEM_PREFIXES))
        for k in system:
            labels.pop(k)
        out.append({"labels": labels, "bytes": int(r.get("total_bytes_billed") or 0),
                    "statement": r.get("statement_type") or "", "system_keys": system})
    return out


def check_jobs(path, final=False):
    jobs = jobs_from_bq(path)
    housekeeping = [j for j in jobs if not j["labels"]]      # CLI queries that carry only the run label
    jobs = [j for j in jobs if j["labels"]]
    want = set(expected_label_sets())
    seen = Counter(label_key(j["labels"]) for j in jobs)
    if set(seen) != want:
        if not final:
            return 2                                   # labels show up shortly after each job; caller retries
        return error("Day 69: job labels differ from the plan",
                     json.dumps({"missing": sorted(want - set(seen)), "unexpected": sorted(set(seen) - want)})[:800])
    unlabelled = [j for j in jobs if "cost_center" not in j["labels"]]
    if unlabelled:
        return error("Day 69: jobs without cost_center", str(len(unlabelled)))
    by_cc = Counter()
    bytes_cc = Counter()
    for j in jobs:
        by_cc[j["labels"]["cost_center"]] += 1
        bytes_cc[j["labels"]["cost_center"]] += j["bytes"]
    sys_keys = sorted({k for j in jobs for k in j["system_keys"]})
    note("Day 69: BigQuery jobs carry the Dataform job labels",
         f"{len(jobs)} jobs, {len(seen)} distinct label sets = plan; jobs by cost_center "
         + ", ".join(f"{k} {by_cc[k]} ({bytes_cc[k] / 2**20:.0f} MiB billed)" for k in sorted(by_cc))
         + f"; {len(housekeeping)} CLI housekeeping jobs with only the run label"
         + f"; system label keys seen: {', '.join(sys_keys) or 'none (CLI run)'}")
    return 0


def check_rows(table, path):
    got = json.loads(Path(path).read_text() or "[]")
    want = run_duckdb()[table]
    norm = [{k: (int(v) if isinstance(want[0][k], int) else v) for k, v in r.items()} for r in got]
    # Compare as multisets: basket_lines has a tie on its ORDER BY key (b015 bagels twice), so BigQuery may return
    # those two rows in either order (fix forward 2026-12-13 after a flaky mismatch on the 12-13 morning run).
    key = lambda r: json.dumps(r, sort_keys=True)  # noqa: E731
    norm, want = sorted(norm, key=key), sorted(want, key=key)
    if norm != want:
        diff = [(w, g) for w, g in zip(want, norm) if w != g][:2]
        return error(f"Day 69: {table} differs from local",
                     json.dumps({"rows": [len(want), len(norm)], "first_diffs": diff})[:800])
    note(f"Day 69: {table}", f"{len(norm)} rows equal the local DuckDB run")
    return 0


def main(argv):
    if len(argv) > 1 and argv[1] == "--check-compiled":
        return check_compiled(argv[2])
    if len(argv) > 1 and argv[1] == "--check-jobs":
        return check_jobs(argv[2], final=len(argv) > 3 and argv[3] == "final")
    if len(argv) > 1 and argv[1] == "--check-rows":
        return check_rows(argv[2], argv[3])
    if len(argv) > 1 and argv[1] == "--order":
        print(ORDER[argv[2]])
        return 0
    res = summarise()
    (HERE / "result.json").write_text(json.dumps(
        {"engine": "DuckDB + label plan (local) / Dataform CLI on BigQuery, labels read from JOBS_BY_USER (cloud)",
         **res}, indent=2) + "\n")
    print(json.dumps(res["actions_by_cost_center"]), res["revenue_cents_total"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
