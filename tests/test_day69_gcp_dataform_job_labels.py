"""Day 69 Google Cloud: Dataform job labels. The label plan matches what the real Dataform CLI 3.2.1 compiled
(compiled_labels.json), result.json is current, and the cloud checks accept the planned labels on BigQuery jobs and
reject missing or wrong ones, with no credentials."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-69-dataform-chargeback-labels"
spec = importlib.util.spec_from_file_location("day69_labels", FEATURE / "chargeback_labels.py")
cl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cl)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_is_current():
    assert {k: v for k, v in RESULT.items() if k != "engine"} == json.loads(json.dumps(cl.summarise()))


def test_plan_matches_dataform_cli_compile():
    compiled = json.loads((FEATURE / "compiled_labels.json").read_text())
    assert compiled == {a["action"]: a["labels"] for a in cl.actions()}
    graph = {"tables": [{"target": {"name": k}, "actionDescriptor": {"jobLabels": v}} for k, v in compiled.items()]}
    p = FEATURE.parent / "_tmp_compiled.json"
    try:
        p.write_text(json.dumps(graph))
        assert cl.check_compiled(p) == 0
        graph["tables"][0]["actionDescriptor"]["jobLabels"] = {"program": "cloud-microfeatures"}
        p.write_text(json.dumps(graph))
        assert cl.check_compiled(p) == 1
    finally:
        p.unlink(missing_ok=True)


def test_defaults_overrides_and_assertion_inheritance():
    acts = {a["action"]: a["labels"] for a in cl.actions()}
    assert cl.settings()["defaultJobLabels"]["cost_center"] == "grocery-analytics"
    assert acts["store_leaderboard"] == cl.settings()["defaultJobLabels"]          # no jobLabels: defaults only
    assert acts["aisle_mix"]["cost_center"] == "merchandising"                       # override wins
    assert acts["aisle_mix"]["program"] == "cloud-microfeatures"                     # other defaults kept
    sales = acts["store_daily_sales"]
    assert [v for k, v in acts.items() if "assertions" in k] == [sales, sales]       # assertions inherit
    assert RESULT["actions_by_cost_center"] == {"grocery-analytics": 1, "merchandising": 1, "platform": 1,
                                                "store-ops": 3}
    assert RESULT["distinct_label_sets"] == 4 and RESULT["basket_lines"] == 27


def _jobs(tmp_path, label_sets, extra=()):
    rows = []
    for labels in label_sets:
        lab = [{"key": "run_id", "value": "mf_day69_1"}] + [{"key": k, "value": v} for k, v in labels.items()]
        rows.append({"statement_type": "CREATE_TABLE_AS_SELECT", "total_bytes_billed": "10485760", "labels": lab})
    rows += list(extra)
    p = tmp_path / "jobs.json"
    p.write_text(json.dumps(rows))
    return p


def test_check_jobs(tmp_path):
    acts = cl.actions()
    sets = [a["labels"] for a in acts] + [acts[0]["labels"]]          # assertions may run more than one job
    housekeeping = {"statement_type": "SELECT", "total_bytes_billed": "0",
                    "labels": [{"key": "run_id", "value": "mf_day69_1"}]}
    with_system = dict(acts[1]["labels"], dataform_repository_id="r")
    assert cl.check_jobs(_jobs(tmp_path, sets + [with_system], [housekeeping])) == 0
    missing = [a["labels"] for a in acts if a["action"] != "aisle_mix"]
    assert cl.check_jobs(_jobs(tmp_path, missing)) == 2                  # not final: caller waits and retries
    assert cl.check_jobs(_jobs(tmp_path, missing), final=True) == 1
    wrong = sets + [{"program": "cloud-microfeatures", "cost_center": "marketing"}]
    assert cl.check_jobs(_jobs(tmp_path, wrong), final=True) == 1


def test_check_rows(tmp_path):
    want = cl.run_duckdb()["store_daily_sales"]
    as_bq = [{k: (str(v) if isinstance(v, int) else v) for k, v in r.items()} for r in want]
    p = tmp_path / "out.json"
    p.write_text(json.dumps(as_bq))
    assert cl.check_rows("store_daily_sales", p) == 0
    as_bq[0]["revenue_cents"] = "1"
    p.write_text(json.dumps(as_bq))
    assert cl.check_rows("store_daily_sales", p) == 1


def test_check_rows_ignores_order_of_tied_rows(tmp_path):
    """basket_lines ties on its ORDER BY key (b015 bagels twice): BigQuery may return them either way round."""
    want = cl.run_duckdb()["basket_lines"]
    keys = [(r["store_id"], r["sale_date"], r["basket_id"], r["item"]) for r in want]
    i = next(n for n in range(len(keys) - 1) if keys[n] == keys[n + 1])
    swapped = want[:i] + [want[i + 1], want[i]] + want[i + 2:]
    p = tmp_path / "out.json"
    p.write_text(json.dumps(swapped))
    assert cl.check_rows("basket_lines", p) == 0
    p.write_text(json.dumps(swapped[:-1]))
    assert cl.check_rows("basket_lines", p) == 1


def test_cloud_script_has_cleanup_and_no_secrets():
    sh = (FEATURE / "cloud.sh").read_text()
    assert "trap cleanup EXIT" in sh and "bq --quiet rm -r -f -d" in sh
    assert "--job-labels" in sh and "JOBS_BY_USER" in sh and "--maximum_bytes_billed=20971520" in sh
    assert "@dataform/cli@3.2.1" in sh
    assert sh.index("pip install -q duckdb") < sh.index("--check-rows")      # gcp job has no DuckDB preinstalled
