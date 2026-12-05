"""Day 61 Google Cloud: the planted migration defects, the Python reference agrees with a DuckDB full-outer-join
comparison of the real DuckDB source against the migrated rows, the validator config is well formed, and the
results.json check accepts the right findings and rejects wrong or missing ones. No credentials."""
import importlib.util
import json
from pathlib import Path

import duckdb
import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-61-shelf-price-migration-validation"
spec = importlib.util.spec_from_file_location("validate_check61", FEATURE / "validate_check.py")
vc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vc)
SRC = vc.load()
TGT = vc.migrate(SRC)
EXP = vc.expected(SRC, TGT)


def test_fixture_and_planted_defects():
    assert len(SRC) == 40 and len({(r["store_id"], r["sku"]) for r in SRC}) == 40
    assert EXP["source_rows"] == 40 and EXP["target_rows"] == 39
    assert EXP["source_only_rows"] == 1 and EXP["target_only_rows"] == 0
    assert EXP["mismatched_cells"] == {"shelf_price": 1, "on_promo": 1, "effective_on": 1}
    assert EXP["mismatched_rows"] == 3
    egg = {(r["store_id"], r["sku"]): r for r in TGT}[vc.PRICE_TYPO]
    assert str(egg["shelf_price"]) == "3.94"


def test_reference_matches_duckdb(tmp_path):
    db = str(tmp_path / "pos.duckdb")
    vc.build_duckdb(db, SRC)
    con = duckdb.connect(db)
    con.execute("CREATE TABLE tgt AS SELECT * FROM main.shelf_prices WHERE false")
    con.executemany("INSERT INTO tgt VALUES (?, ?, ?, ?, ?)",
                    [[r["store_id"], r["sku"], r["shelf_price"], r["on_promo"], r["effective_on"]] for r in TGT])
    con.execute("CREATE VIEW src AS SELECT * FROM main.shelf_prices")
    so, to, price, promo, eff = con.execute(vc.DUCKDB_CHECK).fetchone()
    assert (so, to) == (EXP["source_only_rows"], EXP["target_only_rows"])
    assert {"shelf_price": price, "on_promo": promo, "effective_on": eff} == {
        c: EXP["mismatched_cells"].get(c, 0) for c in vc.VALUE_COLS}
    assert str(con.execute("SELECT sum(shelf_price) FROM main.shelf_prices").fetchone()[0]) == EXP["source_price_sum"]


def test_target_sql_and_config():
    sql = vc.target_sql("proj.ds", TGT)
    assert sql.startswith("CREATE TABLE `proj.ds.shelf_prices`") and sql.count("DATE '") == 39
    assert not sql.lstrip().startswith("--")
    cfg = json.loads(vc.config_yaml("bkt", "proj", "ds", "res", "/tmp/pos.duckdb"))
    assert all(n.isalnum() for n in cfg["connections"])
    assert cfg["connections"]["target"]["dataset"] == "ds"
    assert cfg["connections"]["pos"] == {"dialect": "duckdb", "url": "jdbc:duckdb:/tmp/pos.duckdb"}
    assert cfg["googleCloudStorage"]["gcsPath"] == "gs://bkt/validation"
    tbl = cfg["tables"][0]
    assert tbl["sourceTable"]["comparisonKeys"] == ["store_id", "sku"]


def sample_results(**over):
    t = {"overallStatus": "COMPLETED_WITH_MISMATCHES", "sourceTotalRowCount": "40", "targetTotalRowCount": 39,
         "joinedRowCount": 39, "sourceOnlyRowCount": 1, "targetOnlyRowCount": 0,
         "columnMismatchStats": {"store_id": {"mismatchCount": 0}, "sku": {"mismatchCount": 0},
                                 "shelf_price": {"mismatchCount": 1, "diffMethod": "SUBTRACTION"},
                                 "on_promo": {"mismatchCount": "1"}, "EFFECTIVE_ON": {"mismatchCount": 1}},
         "aggregateStats": {"shelf_price_SUM": {"matchResult": "MISMATCH"}, "sku_COUNT": {"matchResult": "MATCH"}}}
    t.update(over)
    return {"startedAt": "x", "finishedAt": "y", "tables": t}


def test_compare_accepts_the_planted_defects():
    found = vc.summarize(sample_results())
    assert found["mismatched_cells"] == EXP["mismatched_cells"]
    assert found["failed_aggregates"] == ["shelf_price_SUM"]
    assert vc.compare(found, EXP) == []


@pytest.mark.parametrize("over", [
    {"overallStatus": "ERROR", "errorMessage": "table not found"},
    {"overallStatus": "COMPLETED"},
    {"sourceOnlyRowCount": 0},
    {"targetTotalRowCount": 40},
    {"columnMismatchStats": {"shelf_price": {"mismatchCount": 1}}},
    {"columnMismatchStats": {"shelf_price": {"mismatchCount": 2}, "on_promo": {"mismatchCount": 1},
                             "effective_on": {"mismatchCount": 1}}},
])
def test_compare_rejects_wrong_findings(over):
    assert vc.compare(vc.summarize(sample_results(**over)), EXP)


def test_compare_cli(tmp_path, capsys):
    p = tmp_path / "results.json"
    p.write_text(json.dumps(sample_results()))
    assert vc.main(["--compare", str(p)]) == 0
    assert "all 4 planted defects found" in capsys.readouterr().out
    p.write_text(json.dumps(sample_results(sourceOnlyRowCount=None)))
    assert vc.main(["--compare", str(p)]) == 1


def test_source_name_and_why():
    cfg = json.loads(vc.config_yaml("b", "p", "d", "r", "/x.duckdb", "shelf_prices"))
    assert cfg["tables"][0]["sourceTable"]["name"] == "shelf_prices"
    log = ("03:27:09 INFO: sampling\njava.lang.RuntimeException: boom\n\tat a.b(C.java:1)\n"
           "Caused by: java.sql.SQLException: Catalog Error: Table with name x does not exist!\n\tat d.e(F.java:2)\n"
           "03:27:10 SEVERE: 1 table(s) failed sampling. See logs for details.\n")
    text = vc.why(log)
    assert "Catalog Error" in text and "SEVERE" in text and "C.java" not in text
