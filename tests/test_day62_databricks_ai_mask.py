"""Day 62 Databricks: the reference masker follows ai_mask 2.0's documented placeholders, the regex guard catches the
raw notes and passes the masked ones, result.json is current, the SQL uses version 2.0, and the cloud checks accept a
well-formed response and report leaks. No credentials."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-62-order-notes-ai-mask"
spec = importlib.util.spec_from_file_location("day62_mask", FEATURE / "mask_notes.py")
mn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mn)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_json_is_current():
    assert {k: v for k, v in RESULT.items() if k != "engine"} == json.loads(json.dumps(mn.summarise()))


def test_labels_are_in_the_notes():
    for n in mn.notes():
        for cls, v in n["pii"]:
            assert cls in mn.CLASSIFIERS and v in n["note"], (n["id"], v)
        for w in n["keep"]:
            assert w in n["note"]


def test_placeholder_rules():
    assert mn.reference_mask("Call Ann Lee or Bo Kim, Ann Lee", [["NAME", "Ann Lee"], ["NAME", "Bo Kim"],
                                                              ["NAME", "Ann Lee"]]) == \
        "Call [NAME_1] or [NAME_2], [NAME_1]"
    assert mn.reference_mask("Text 312-555-0101", [["PHONE_NUMBER", "312-555-0101"]]) == "Text [PHONE_NUMBER]"


def test_headlines():
    assert RESULT["notes"] == 12 and RESULT["values_labelled"] == 18
    assert RESULT["guard_hits_raw"] == 6 and RESULT["guard_hits_masked"] == 0 and RESULT["reference_leaks"] == 0
    assert RESULT["grocery_words_kept"] == RESULT["grocery_words"]
    assert RESULT["example"]["masked"] == "Leave at side door. Call [NAME] at [PHONE_NUMBER] if the oat milk is out."


def test_sql_uses_version_2():
    s = mn.sql()
    assert "options => map('version', '2.0')" in s and "array('NAME', 'EMAIL_ADDRESS'" in s
    assert s.count("\n    (") == 12


def fake_rows(override=None):
    rows = []
    for n in mn.notes():
        resp = mn.reference_mask(n["note"], n["pii"])
        if override and n["id"] in override:
            resp = override[n["id"]]
        rows.append([str(n["id"]), json.dumps({"response": resp, "metadata": {"version": "2.0"},
                                               "error_message": None})])
    return mn.parse(rows)


def test_check_and_score_on_reference_output():
    got = fake_rows()
    assert mn.check(got) == []
    s = mn.score(got)
    assert s["exact_matches"] == 12 and s["values_leaked"] == 0 and s["guard_held_back"] == []
    assert s["placeholders"] == 18 - 0


def test_score_reports_a_leak():
    got = fake_rows({5: "No substitutions on baby formula. Text 773-555-0198 when outside."})
    assert mn.check(got) == []
    s = mn.score(got)
    assert s["values_leaked"] == 1 and s["leaked_in"] == [5] and s["guard_held_back"] == [5]


def test_check_rejects_errors_and_v1():
    got = fake_rows()
    got[3] = {"response": None, "metadata": {"version": "2.0"}, "error_message": "detection failed"}
    got[4] = {"response": "x", "metadata": {"version": "1.0"}, "error_message": None}
    del got[12]
    p = mn.check(got)
    assert len(p) == 3 and any("version" in x for x in p)


def test_refusals_are_classified():
    assert mn.compute_refused("The request could not be processed by the warehouse")
    assert mn.preview_off("ai_mask version 2.0 is not enabled for this workspace")
