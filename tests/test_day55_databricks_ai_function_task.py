"""Day 55 Databricks: the job spec follows the AI Function task rules, the keyword baseline misses the tricky
messages, and the cloud check accepts a good labelling and rejects errors, unknown labels and weak agreement
(no cloud)."""
import importlib.util
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-55-order-issue-ai-task"
spec = importlib.util.spec_from_file_location("triage_day55", FEATURE / "triage.py")
tr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tr)

GOLD = {m: g for m, _, g in tr.MESSAGES}


def test_job_spec_follows_skill_rules():
    s = tr.job_spec("main")
    assert tr.check_spec(s) == []
    task = s["tasks"][0]
    assert set(task) == {"task_key", "ai_function_task"}  # no compute settings
    a = task["ai_function_task"]
    assert a["delta_table"] == {"table_name": "main.cmf_day55_order_issues.order_messages",
                                "input_column": "message", "merge_key_columns": ["message_id"]}
    assert a["output"]["table"] == "message_labels"
    assert len(a["ai_classify"]["inline_labels"]["labels"]) == 7


def test_check_spec_catches_mistakes():
    bad = tr.job_spec("main")
    bad["tasks"][0]["environment_key"] = "default"
    bad["tasks"][0]["ai_function_task"]["ai_classify"]["inline_labels"]["labels"] *= 2
    errors = tr.check_spec(bad)
    assert "AI Function tasks take no compute settings" in errors and "2-10 unique, non-empty inline labels" in errors


def test_data_and_keyword_baseline():
    assert len(tr.MESSAGES) == 24 and set(GOLD.values()) == {n for n, _ in tr.LABELS}
    local = tr.run_local()
    assert local["agreement_keyword"] == 0.792
    assert local["agreement_keyword"] < tr.MIN_AGREEMENT


def cloud(labels, **override):
    out = {m: {"label": labels[m], "function_error": None, "error": None} for m in labels}
    out.update(override)
    return out


def test_compare_accepts_good_labels():
    good = dict(GOLD, M03="damaged_item")  # one disagreement is fine
    errors, s = tr.compare(cloud(good))
    assert errors == [] and s["agreement_ai_task"] == 0.958 and s["disagreements"] == {"M03": "damaged_item"}


def test_compare_rejects_errors_unknown_and_weak():
    assert tr.compare(cloud(GOLD, M05={"label": None, "function_error": "rate limited", "error": None}))[0] == \
        ["M05: rate limited"]
    assert "not one of the 7" in tr.compare(cloud(dict(GOLD, M06="refund")))[0][0]
    missing = dict(GOLD)
    missing.pop("M24")
    assert tr.compare(cloud(missing))[0] == ["M24: no output row"]
    kw = tr.run_local()["keyword"]
    assert "below" in tr.compare(cloud(kw))[0][0]


def test_redact(monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc-example.cloud.databricks.com")
    assert tr._redact("dbc-example.cloud.databricks.com job 123456789 a@b.com") == "<host> job <id> <user>"
