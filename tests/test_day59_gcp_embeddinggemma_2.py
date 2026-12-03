"""Day 59 Google Cloud: the recall bulletins put the recalled product past token 2,048 and under 8,192, the local
baselines hold, the SQL is safe and shaped as cloud.sh expects, and the check step accepts good BigQuery output and
catches an identical-embedding (truncated) run. No credentials."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-59-recall-notices-embeddinggemma-2"
spec = importlib.util.spec_from_file_location("recall_match59", FEATURE / "recall_match.py")
rm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rm)
DATA = rm.load()


def test_bulletins_are_long_enough_and_short_enough():
    tmpl = rm.template()
    lo, hi = rm.est_tokens(tmpl)
    assert lo > rm.GEMMA_300M_MAX_TOKENS * 1.5          # affected section is well past token 2,048
    for n in DATA["notices"]:
        b = rm.bulletin(n)
        assert b.startswith(tmpl) and b.endswith(n["tail"])
        assert rm.est_tokens(b)[1] < rm.GEMMA_2_MAX_TOKENS * 0.75   # and well inside 8,192
        assert "Affected product." in n["tail"]


def test_local_result():
    res = rm.summarise_local(DATA)
    assert res["heads_identical_at_2048_tokens"] is True
    assert res["word_overlap_full_top1"] == 6
    assert res["word_overlap_first_2048_tokens_top1"] <= 1
    saved = json.loads((FEATURE / "result.json").read_text())
    assert {k: saved[k] for k in res if k != "headline"} == {k: v for k, v in res.items() if k != "headline"}


def test_sql_shape():
    for model in rm.MODELS:
        q = rm.sql(DATA, model)
        assert q.startswith("--")
        assert q.count(f"model => '{model}'") == 2
        assert "COSINE_DISTANCE" in q and q.count("STRUCT('''QB-") == 6
    with pytest.raises(ValueError):
        rm.sql(DATA, "text-embedding-005")
    with pytest.raises(ValueError):
        rm._q("a ''' b")


def _rows(sim, max_other=0.9, status=""):
    out = []
    for n in DATA["notices"]:
        for p in DATA["products"]:
            out.append({"notice_id": n["notice_id"], "sku": p["sku"], "chars": "20000", "notice_dims": "768",
                        "product_dims": "768", "notice_status": status, "product_status": "",
                        "sim": None if status else str(sim(n, p)), "max_sim_other_notice": str(max_other)})
    return out


def test_check_good_run():
    rows = _rows(lambda n, p: 0.6 if n["sku"] == p["sku"] else 0.4)
    errors, warnings, s = rm.check(DATA, "embeddinggemma-2", rows)
    assert errors == [] and warnings == []
    assert (s["top1_raw"], s["top1_centred"], s["dims"]) == (6, 6, 768)


def test_check_centred_rescues_template_bias():
    # every bulletin is closest to the bagels in raw score, but each still leans to its own product
    def sim(n, p):
        return (0.7 if p["sku"] == "BAGL-4PK" else 0.4) + (0.05 if n["sku"] == p["sku"] else 0.0)
    errors, _, s = rm.check(DATA, "embeddinggemma-2", _rows(sim))
    assert errors == [] and s["top1_raw"] == 1 and s["top1_centred"] == 6


def test_check_truncated_run_fails():
    rows = _rows(lambda n, p: 0.5 if p["sku"] == "SPIN-200" else 0.3, max_other=1.0)
    errors, _, s = rm.check(DATA, "embeddinggemma-300m", rows)
    assert any("embed the same" in e for e in errors)
    assert any("only" in e for e in errors)


def test_check_status_and_cli(tmp_path, capsys):
    errors, _, _ = rm.check(DATA, "embeddinggemma-2", _rows(None, status="input too long"))
    assert any("status" in e for e in errors)
    out = tmp_path / "bq.json"
    out.write_text("WARNING: --scopes ignored\n" + json.dumps(_rows(lambda n, p: 0.6 if n["sku"] == p["sku"] else 0.4)))
    assert rm.main(["--check", "embeddinggemma-2", str(out)]) == 0
    assert "::notice title=Day 59 embeddinggemma-2::" in capsys.readouterr().out
    out.write_text(json.dumps(_rows(lambda n, p: 0.5, max_other=1.0)))
    assert rm.main(["--check", "embeddinggemma-2", str(out)]) == 1
    assert rm.main(["--check", "embeddinggemma-300m", str(out)]) == 0   # warning-only model
