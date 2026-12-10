"""Day 66 Google Cloud: DuckDB's BIT aggregates and plain Python sets agree on the chain rollups, the planted outage
and resend are found, the BigQuery SQL inlines every bitmap as 4 BYTES, and the compare step accepts BigQuery-shaped
output (upper-case hex, --scopes warning) and catches a wrong bit."""
import importlib.util
import re
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-66-oos-day-bitmaps"
spec = importlib.util.spec_from_file_location("oos_bitmaps66", FEATURE / "oos_bitmaps.py")
ob = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ob)


def _bq_rows(res):
    rows = [{"kind": "product", "k1": sku, "k2": "", "any_store": p["any_store"].upper(),
             "every_store": p["every_store"].upper(), "resend_diff": None,
             "any_store_days": str(len(ob.hex_to_days(p["any_store"])))} for sku, p in res["products"].items()]
    rows += [{"kind": "resend", "k1": k.split("/")[0], "k2": k.split("/")[1], "any_store": None, "every_store": None,
              "resend_diff": h.upper(), "any_store_days": None} for k, h in res["resends"].items()]
    return rows


def test_bit_helpers():
    assert ob.bits_to_hex(ob.to_bits({0})) == "80000000"
    assert ob.bits_to_hex(ob.to_bits({27})) == "00000010"
    assert ob.hex_to_days("80000010") == [0, 27]
    assert ob.day_label(17) == "2026-11-26"


def test_duckdb_matches_python_reference():
    rows = ob.make_rows()
    assert len(rows) == 4 * 8 + 3
    assert ob.diff(ob.local_result(rows), ob.expected(rows)) == []


def test_planted_outage_and_resend_found():
    s = ob.summarise(ob.expected(ob.make_rows()))
    assert s["chain_wide_outages"] == {"EG-12": ["2026-11-26", "2026-11-27", "2026-11-28"]}
    assert set(s["resend_changed_days"]) == {"den-02/MK-1G", "den-02/CR-12", "den-02/PM-15"}
    assert all(len(v) == 2 for v in s["resend_changed_days"].values())


def test_sql_inlines_every_bitmap():
    rows = ob.make_rows()
    q = ob.bq_sql(rows)
    assert "{uploads}" not in q and q.count("FROM_HEX('") == len(rows)
    assert "BIT_OR(oos)" in q and "BIT_AND(oos)" in q and "BIT_XOR(oos)" in q
    # BigQuery types a bare NULL as INT64 in UNION ALL (first cloud run failed on it): every NULL is cast
    assert re.findall(r"(?<!CAST\()NULL(?! AS)", q.split("WITH uploads")[1]) == []
    g = ob.guard_sql(rows)
    hexes = re.findall(r"FROM_HEX\('([0-9a-f]+)'\)", g)
    assert sorted(len(h) for h in hexes) == [6, 8]


def test_compare_accepts_matching(tmp_path, capsys):
    out = tmp_path / "out.json"
    out.write_text("Warning: --scopes ...\n" + json.dumps(_bq_rows(ob.expected(ob.make_rows()))))
    assert ob.main("--compare", str(out)) == 0
    text = capsys.readouterr().out
    assert "::notice" in text and "::error" not in text and "EG-12" in text


def test_compare_catches_wrong_bit(tmp_path, capsys):
    res = ob.expected(ob.make_rows())
    res["products"]["BT-1"]["every_store"] = "00000001"
    out = tmp_path / "out.json"
    out.write_text(json.dumps(_bq_rows(res)))
    assert ob.main("--compare", str(out)) == 1
    assert "::error" in capsys.readouterr().out
