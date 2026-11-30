"""Day 56 Google Cloud: the committed data is the generator's output, the local baselines order as expected, the SQL
calls AI.EVALUATE in classification mode (with an optional model pin), and the cloud check accepts good metrics,
rejects majority-level or missing ones and treats the TabFM 1.0 comparison as warning-only (no cloud)."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-56-substitution-tabfm-evaluate"
spec = importlib.util.spec_from_file_location("subs_day56", FEATURE / "subs.py")
subs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subs)

ROWS = subs.load_rows()
CTX, HELD = subs.split(ROWS)
LOCAL = subs.run_local(ROWS)


def test_data_is_reproducible():
    assert subs.make_data() == ROWS
    assert (len(CTX), len(HELD)) == (160, 40)


def test_local_baselines():
    assert (LOCAL["acc_majority"], LOCAL["acc_same_brand_rule"], LOCAL["acc_logistic"]) == (0.6, 0.7, 0.8)
    assert LOCAL["majority_label"] is False


def test_sql_shape():
    sql = subs.bigquery_sql(ROWS)
    assert "AI.EVALUATE(" in sql and "label_col => 'accepted')" in sql and "model =>" not in sql
    assert "{context}" not in sql and "{held_out}" not in sql
    assert sql.count("STRUCT(") == 200 and "order_line" not in sql  # no ID column, so it can't become a feature
    assert "label_col => 'accepted',\n  model => 'TabFM 1.0')" in subs.bigquery_sql(ROWS, "TabFM 1.0")


def row(acc, **extra):
    return [{"accuracy": str(acc), "precision": "0.7", "recall": "0.6", "ai_evaluate_status": "", **extra}]


def test_compare_accepts_good_metrics_and_comparison():
    errors, warnings, summary = subs.compare(row(0.825), ROWS, row(0.8))
    assert errors == [] and warnings == []
    assert summary["accuracy_tabfm_default"] == 0.825 and summary["accuracy_tabfm_1_0"] == 0.8
    assert summary["metrics"]["recall"] == 0.6


def test_compare_rejects_majority_level_missing_and_status():
    assert "not above the majority" in subs.compare(row(0.6), ROWS)[0][0]
    assert subs.compare([], ROWS)[0] == ["AI.EVALUATE returned no rows"]
    assert "no accuracy metric" in subs.compare([{"log_loss": "0.5"}], ROWS)[0][0]
    assert "ai_evaluate_status" in subs.compare(row(0.9, ai_evaluate_status="bad label"), ROWS)[0][0]


def test_warnings():
    errors, warnings, _ = subs.compare(row(0.65), ROWS, [])
    assert errors == [] and len(warnings) == 2  # far behind logistic; TabFM 1.0 comparison missing


def test_read_bq_skips_warning_line(tmp_path):
    p = tmp_path / "out.json"
    p.write_text("WARNING: --scopes ...\n" + json.dumps(row(0.8)))
    assert subs.find_accuracy(subs.metrics(subs.read_bq(str(p)))) == 0.8
