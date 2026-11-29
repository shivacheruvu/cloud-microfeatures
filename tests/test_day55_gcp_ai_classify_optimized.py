"""Day 55 Google Cloud: the shopping-list aisle key, the keyword-lookup baseline, the AI.CLASSIFY optimized-mode SQL
(three call forms) and the cloud-output check (a warning line before the JSON, NULLs, labels outside the aisles,
misses, missing rows)."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-55-list-aisles-classify-optimized"
spec = importlib.util.spec_from_file_location("aisles55", FEATURE / "aisles.py")
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)


def test_answer_key_and_result_json():
    rows = {r["line_no"]: r for r in a.lines()}
    assert len(rows) == 40 and {r["aisle"] for r in rows.values()} == set(a.AISLES)
    assert rows[2]["aisle"] == "frozen" and rows[26]["aisle"] == "meat_seafood"   # frozen turkey vs ground turkey
    assert rows[22]["aisle"] == "produce" and rows[23]["aisle"] == "pantry"        # fresh vs dried sage
    saved = json.loads((FEATURE / "result.json").read_text())
    s = a.local_summary()
    assert {k: saved[k] for k in s} == json.loads(json.dumps(s))


def test_keyword_lookup_is_generic():
    assert a.keyword_aisle("canned pumpkin puree") == "produce"     # first word in the lookup wins: a known miss
    assert a.keyword_aisle("frozen green beans") == "frozen"
    assert a.keyword_aisle("paper towels 6 rolls") == "household"   # plural -> singular
    assert a.keyword_aisle("mystery item") == "pantry"
    assert a.local_summary()["keyword_baseline"]["correct"] == 29


def test_sql_forms():
    q1, q2, q3 = a.sql(1), a.sql(2), a.sql(3)
    for q in (q1, q2, q3):
        assert not q.lstrip().startswith("SELECT")  # starts with a comment: SQL must go in on stdin
        assert q.count("optimization_mode => 'MINIMIZE_COST')") == 1 and q.count("STRUCT(") == 40
        assert "max_error_ratio" not in q            # not supported together with MINIMIZE_COST
    assert q1.count("AI.CLASSIFY(") == 2 and "optimization_mode => 'MAXIMIZE_QUALITY'" in q1
    assert q2.count("AI.CLASSIFY(") == 1 and "NULL AS quality" in q2 and '("frozen", ' in q2
    assert '("frozen", ' not in q3 and "Store aisles: produce:" in q3


def _out(tmp_path, cost=None, quality=None, prefix="", drop=()):
    rows = []
    for r in a.lines():
        n = r["line_no"]
        if n in drop:
            continue
        rows.append({"line_no": str(n), "cost": (cost or {}).get(n, r["aisle"]),
                     "quality": (quality or {}).get(n, r["aisle"])})
    p = tmp_path / "out.json"
    p.write_text(prefix + json.dumps(rows))
    return str(p)


def test_compare_pass(tmp_path, capsys):
    assert a.compare(_out(tmp_path, prefix="WARNING: --scopes\n"), 1) == 0
    out = capsys.readouterr().out
    assert "40/40 right (accuracy 1.0), 0 NULL; wrong: none" in out
    assert "agree on 40/40" in out and "Keyword lookup: 29/40" in out and "::warning" not in out


def test_misses_disagreement_and_warning(tmp_path, capsys):
    assert a.compare(_out(tmp_path, cost={2: "meat_seafood", 3: " Produce "}, quality={2: "meat_seafood"}), 1) == 0
    out = capsys.readouterr().out
    assert "wrong: 2:meat_seafood, 3:produce." in out and "agree on 39/40" in out
    bad = {n: "household" for n in range(1, 11)}
    assert a.compare(_out(tmp_path, cost=bad), 2) == 0
    out = capsys.readouterr().out
    assert "::warning" in out and "MAXIMIZE_QUALITY" not in out


def test_compare_failures(tmp_path, capsys):
    assert a.compare(_out(tmp_path, cost={n: None for n in range(1, 6)}), 1) == 1   # 5 NULLs
    assert a.compare(_out(tmp_path, cost={1: "deli"}), 1) == 1                      # not an aisle
    assert a.compare(_out(tmp_path, drop=(7,)), 1) == 1
    out = capsys.readouterr().out
    assert out.count("::error") == 3
    assert a.compare(_out(tmp_path, cost={1: None, 2: None}), 1) == 0              # a few NULLs are reported
    assert "2 NULL" in capsys.readouterr().out
    p = tmp_path / "x.json"
    p.write_text("not json [")
    assert a.compare(str(p), 1) == 1
