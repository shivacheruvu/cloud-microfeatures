"""Day 61 Google Cloud: a store POS shelf-price table "migrated" from DuckDB to BigQuery with four planted migration
defects, checked by the BigQuery Migration Service validation tool (migration validation service, Preview,
2026-11-19). The validator must find exactly the defects the local reference finds.

Local (no credentials):  python validate_check.py               -> local reference, writes result.json
Cloud steps (cloud.sh):  --build-duckdb PATH                     -> the source: DuckDB file with main.shelf_prices
                         --target-sql DATASET                    -> GoogleSQL DDL + INSERT of the migrated (defective) rows
                         --config DIR BUCKET PROJECT DS RES_DS DB [NAME] -> DIR/validation-config.yaml
                         --why LOG                               -> the root-cause lines of a failed client log
                         --compare RESULTS.json                  -> validator vs local reference, ::notice / ::error
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data" / "shelf_prices.csv"
KEYS = ("store_id", "sku")
VALUE_COLS = ("shelf_price", "on_promo", "effective_on")
TABLE = "shelf_prices"

# The planted migration defects: what a careless export/load does to a price table.
DROPPED = (3, "SKU-OAT-1L")          # a row lost in the load
PRICE_TYPO = (2, "SKU-EGG-12")       # 3.49 keyed as 3.94 (transposed digits)
PROMO_FLIP = (4, "SKU-BAN-1KG")      # boolean flipped by a bad 'Y'/'N' mapping
DATE_SHIFT = (1, "SKU-CHK-BRS")      # date moved one day by a time-zone conversion


def load() -> list[dict]:
    with DATA.open() as f:
        return [{"store_id": int(r["store_id"]), "sku": r["sku"], "shelf_price": Decimal(r["shelf_price"]),
                 "on_promo": r["on_promo"] == "true", "effective_on": date.fromisoformat(r["effective_on"])}
                for r in csv.DictReader(f)]


def migrate(rows: list[dict]) -> list[dict]:
    """The target side: the same rows after a flawed migration."""
    out = []
    for r in rows:
        key = (r["store_id"], r["sku"])
        if key == DROPPED:
            continue
        r = dict(r)
        if key == PRICE_TYPO:
            s = f"{r['shelf_price']:.2f}"
            r["shelf_price"] = Decimal(s[:-2] + s[-1] + s[-2])
        if key == PROMO_FLIP:
            r["on_promo"] = not r["on_promo"]
        if key == DATE_SHIFT:
            r["effective_on"] = r["effective_on"] + timedelta(days=1)
        out.append(r)
    return out


def expected(source: list[dict], target: list[dict]) -> dict:
    """What a row-level validation must report: row counts, rows on one side only, mismatched cells per column."""
    s = {(r["store_id"], r["sku"]): r for r in source}
    t = {(r["store_id"], r["sku"]): r for r in target}
    joined = s.keys() & t.keys()
    per_col = {c: sum(1 for k in joined if s[k][c] != t[k][c]) for c in VALUE_COLS}
    rows_changed = sum(1 for k in joined if any(s[k][c] != t[k][c] for c in VALUE_COLS))
    return {
        "source_rows": len(s), "target_rows": len(t), "joined_rows": len(joined),
        "source_only_rows": len(s.keys() - t.keys()), "target_only_rows": len(t.keys() - s.keys()),
        "mismatched_cells": {c: n for c, n in per_col.items() if n},
        "mismatched_rows": rows_changed,
        "source_price_sum": str(sum(r["shelf_price"] for r in source)),
        "target_price_sum": str(sum(r["shelf_price"] for r in target)),
    }


DUCKDB_CHECK = """
SELECT count(*) FILTER (WHERE t.sku IS NULL)                                   AS source_only_rows,
       count(*) FILTER (WHERE s.sku IS NULL)                                   AS target_only_rows,
       count(*) FILTER (WHERE s.sku IS NOT NULL AND t.sku IS NOT NULL
                          AND s.shelf_price IS DISTINCT FROM t.shelf_price)     AS shelf_price,
       count(*) FILTER (WHERE s.sku IS NOT NULL AND t.sku IS NOT NULL
                          AND s.on_promo IS DISTINCT FROM t.on_promo)           AS on_promo,
       count(*) FILTER (WHERE s.sku IS NOT NULL AND t.sku IS NOT NULL
                          AND s.effective_on IS DISTINCT FROM t.effective_on)   AS effective_on
FROM src s FULL OUTER JOIN tgt t USING (store_id, sku)
"""

DDL = """CREATE TABLE {t} (
  store_id INT64 NOT NULL, sku STRING NOT NULL, shelf_price NUMERIC(9, 2), on_promo BOOL, effective_on DATE
) OPTIONS (description = 'Shelf prices migrated from the store POS (DuckDB); four planted defects');"""


def duckdb_ddl() -> str:
    return ("CREATE TABLE {t} (store_id INTEGER NOT NULL, sku VARCHAR NOT NULL, shelf_price DECIMAL(9, 2), "
            "on_promo BOOLEAN, effective_on DATE, PRIMARY KEY (store_id, sku))")


def build_duckdb(path: str, rows: list[dict]) -> None:
    import duckdb
    con = duckdb.connect(path)
    con.execute(f"DROP TABLE IF EXISTS main.{TABLE}")
    con.execute(duckdb_ddl().format(t=f"main.{TABLE}"))
    con.executemany(f"INSERT INTO main.{TABLE} VALUES (?, ?, ?, ?, ?)",
                    [[r["store_id"], r["sku"], r["shelf_price"], r["on_promo"], r["effective_on"]] for r in rows])
    con.execute("CHECKPOINT")
    con.close()


def target_sql(dataset: str, rows: list[dict]) -> str:
    t = f"`{dataset}.{TABLE}`"
    values = ",\n".join(
        f"({r['store_id']}, '{r['sku']}', NUMERIC '{r['shelf_price']:.2f}', {str(r['on_promo']).upper()}, "
        f"DATE '{r['effective_on'].isoformat()}')" for r in rows)
    return DDL.format(t=t) + f"\nINSERT INTO {t} (store_id, sku, shelf_price, on_promo, effective_on) VALUES\n" \
        + values + ";\n"


def config_yaml(bucket: str, project: str, dataset: str, results_dataset: str, db_path: str,
                source_name: str = f"pos.main.{TABLE}") -> str:
    """One combined validation config (JSON is valid YAML). Connection names are letters and digits only."""
    cfg = {
        "connections": {
            "pos": {"dialect": "duckdb", "url": f"jdbc:duckdb:{db_path}"},
            "target": {"dialect": "bigquery", "projectId": project, "dataset": dataset},
        },
        "googleCloudStorage": {"gcsPath": f"gs://{bucket}/validation"},
        "results": {"projectId": project, "dataset": results_dataset},
        "resultTtlHours": 24,
        "tables": [{
            "sourceTable": {"name": source_name, "connection": "pos", "comparisonKeys": list(KEYS)},
            "targetTable": {"name": f"{dataset}.{TABLE}", "connection": "target"},
            "strategy": "brute_force",
            "disablePartitioning": True,
            "labels": {"feature": "day61"},
        }],
    }
    return json.dumps(cfg, indent=2) + "\n"


# ---------------------------------------------------------------- reading the validator's results.json
def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return None


def summarize(results: dict) -> dict:
    """Pull the comparable numbers out of results.json ({"tables": {...}} with camelCase fields)."""
    t = results.get("tables", results)
    if isinstance(t, list):
        t = t[0] if t else {}
    cols = {}
    for name, st in (t.get("columnMismatchStats") or {}).items():
        n = _num((st or {}).get("mismatchCount"))
        if n:
            cols[name.lower()] = n
    failed_aggs = sorted(k for k, v in (t.get("aggregateStats") or {}).items()
                         if isinstance(v, dict) and str(v.get("matchResult", v.get("match_result", ""))).upper()
                         not in ("", "MATCH", "TRUE", "PASS", "PASSED"))
    return {
        "status": t.get("overallStatus"), "error": t.get("errorMessage"),
        "source_rows": _num(t.get("sourceTotalRowCount")), "target_rows": _num(t.get("targetTotalRowCount")),
        "joined_rows": _num(t.get("joinedRowCount")),
        "source_only_rows": _num(t.get("sourceOnlyRowCount")), "target_only_rows": _num(t.get("targetOnlyRowCount")),
        "mismatched_cells": cols, "failed_aggregates": failed_aggs,
    }


def compare(found: dict, exp: dict) -> list[str]:
    """Problems that make the cloud run fail; empty means the validator found exactly the planted defects."""
    problems = []
    if found["status"] in (None, "ERROR", "SKIPPED", "IN_PROGRESS"):
        problems.append(f"validation status {found['status']}: {found.get('error') or 'no comparison'}")
    for k in ("source_rows", "target_rows", "source_only_rows", "target_only_rows"):
        if found[k] != exp[k]:
            problems.append(f"{k}: validator {found[k]}, local {exp[k]}")
    if found["mismatched_cells"] != exp["mismatched_cells"]:
        problems.append(f"mismatched cells: validator {found['mismatched_cells']}, local {exp['mismatched_cells']}")
    if found["status"] == "COMPLETED" or found["status"] == "HEALED":
        problems.append(f"validator reported {found['status']} although four defects were planted")
    return problems


def why(log: str, limit: int = 1800) -> str:
    """The lines that explain a failed client run (messages and 'Caused by'), without Java stack frames."""
    keep, seen = [], set()
    for line in log.replace("\\t", "\n").splitlines():
        line = line.strip()
        if not line or line.startswith("at ") or line.startswith("..."):
            continue
        if any(w in line for w in ("Caused by", "Exception", "SEVERE", "ERROR", "Error", "WARN", "failed", "Failed")):
            if line not in seen:
                seen.add(line)
                keep.append(line)
    text = " | ".join(keep) or log[-limit:]
    return text[:limit]


def local_result() -> dict:
    src = load()
    tgt = migrate(src)
    exp = expected(src, tgt)
    return {
        "engine": "Python + DuckDB reference / BigQuery Migration Service validation tool, DuckDB source -> BigQuery (cloud)",
        "source_rows": exp["source_rows"], "target_rows": exp["target_rows"],
        "planted_defects": 4, "expected_source_only_rows": exp["source_only_rows"],
        "expected_mismatched_cells": exp["mismatched_cells"],
        "price_sum_source": exp["source_price_sum"], "price_sum_target": exp["target_price_sum"],
        "headline": "Store POS shelf prices (DuckDB) migrated to BigQuery with 4 planted defects; the BigQuery "
                    "migration validation tool must find all 4: 1 lost row, 1 price typo, 1 promo flip, 1 date shift",
    }


def main(argv: list[str]) -> int:
    if not argv:
        res = local_result()
        out = HERE / "result.json"
        old = json.loads(out.read_text()) if out.exists() else {}
        old.update(res)
        out.write_text(json.dumps(old, indent=2) + "\n")
        print(json.dumps(res, indent=2))
        return 0
    cmd = argv[0]
    if cmd == "--build-duckdb":
        build_duckdb(argv[1], load())
        return 0
    if cmd == "--target-sql":
        sys.stdout.write(target_sql(argv[1], migrate(load())))
        return 0
    if cmd == "--config":
        d, bucket, project, ds, res_ds, db = argv[1:7]
        name = argv[7] if len(argv) > 7 else f"pos.main.{TABLE}"
        Path(d).mkdir(parents=True, exist_ok=True)
        (Path(d) / "validation-config.yaml").write_text(config_yaml(bucket, project, ds, res_ds, db, name))
        return 0
    if cmd == "--why":
        print(why(Path(argv[1]).read_text(errors="replace")))
        return 0
    if cmd == "--compare":
        src = load()
        exp = expected(src, migrate(src))
        found = summarize(json.loads(Path(argv[1]).read_text()))
        problems = compare(found, exp)
        if problems:
            for p in problems:
                print(f"::error title=Validator result differs from the local reference::{p}")
            return 1
        cells = ", ".join(f"{c} {n}" for c, n in sorted(found["mismatched_cells"].items()))
        print(f"::notice title=Google Cloud day 61::migration validation {found['status']}: source {found['source_rows']}"
              f" rows, BigQuery {found['target_rows']}, {found['source_only_rows']} source-only row, mismatched cells:"
              f" {cells}; {len(found['failed_aggregates'])} failed aggregates; all 4 planted defects found,"
              f" equal to the local reference")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
