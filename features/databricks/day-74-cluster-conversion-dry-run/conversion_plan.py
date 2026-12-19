"""Day 74 (Databricks): before converting partitioned grocery tables to liquid clustering, ask
**`ALTER TABLE ... REPLACE PARTITIONED BY WITH CLUSTER BY ... DRY RUN`** what the conversion would rewrite
(Databricks platform release notes 2026-12-11, "Liquid clustering conversion dry run"), and plan which tables fit
tonight's rewrite budget.

The dry run returns one row with a `metrics` struct:
  filesRewrite {numFiles, totalSize}   files the conversion would rewrite (files that don't contain all partition
                                       columns) and their bytes
  filesTotal   {numFiles, totalSize}   all data files of the table
  rowTrackingBackfillNeeded            whether the conversion turns on row tracking and backfills row IDs
It changes nothing, runs the same validation as the conversion, and reads Parquet footers to decide.

Locally, three tables are written as real Hive-style partitioned Parquet with DuckDB, and the same rule is applied by
reading each file's footer with pyarrow:
  * pos_sales        PARTITIONED BY (sale_date), 30 days: no file carries sale_date -> every file is rewritten;
  * store_inventory  PARTITIONED BY (store_id), 6 stores x 3 loads; UniForm (IcebergCompatV2, which writes partition
                     values into the data files) was turned on before the 2nd load -> only the 1st load is rewritten;
                     row tracking is already on;
  * deliveries       PARTITIONED BY (supplier, week), written with UniForm from the start -> no file is rewritten,
                     but row tracking is off, so the conversion backfills row IDs.
The planner converts the cheapest tables first while the rewritten files fit the nightly budget (20 files).

  python conversion_plan.py               # local: write the files, predict the dry-run metrics, plan, result.json
  python conversion_plan.py --sql         # print the Databricks SQL of the cloud scenario
  python conversion_plan.py --databricks  # serverless SQL warehouse via the Statement Execution API (cloud.sh)

Cloud scenario (scratch schema workspace.cmf_day74_convert): create a small pos_sales table partitioned by
sale_date, insert 3 days in 3 statements, then DRY RUN: filesTotal must equal DESCRIBE DETAIL's numFiles and
sizeInBytes, filesRewrite must be every file (no file carries sale_date), and the table version and partitioning must
be unchanged afterwards. Then the real conversion: partitionColumns becomes empty and clusteringColumns
[store_id, sale_date]; every row is still there. A refused workspace is a warning (the local model stands).
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Databricks day 74"
CATALOG, SCHEMA = "workspace", "cmf_day74_convert"
BUDGET_FILES = 20
STORES = ["chi01", "chi02", "chi03", "chi04", "chi05", "chi06"]
SUPPLIERS = ["dairyco", "farmfresh", "grainworks", "seaside"]
START = date(2026, 11, 1)

# table -> (partition columns, clustering columns to convert to, row tracking already on?, loads)
# a load is (select SQL over DuckDB range(), writes partition columns into the files?)
TABLES = {
    "pos_sales": (("sale_date",), ("store_id", "sale_date"), False, [
        (f"SELECT DATE '{START}' + CAST(i // 6 AS INTEGER) AS sale_date, 'chi0' || (i % 6 + 1) AS store_id, "
         "CAST(i * 37 % 500 AS DOUBLE) / 10 AS sales FROM range(180) t(i)", False),
    ]),
    "store_inventory": (("store_id",), ("store_id", "sku"), True, [
        ("SELECT 'chi0' || (i % 6 + 1) AS store_id, 'sku' || (i // 6) AS sku, i % 40 AS on_hand "
         f"FROM range(120) t(i) /* load {n} */", n > 1) for n in (1, 2, 3)
    ]),
    "deliveries": (("supplier", "week"), ("supplier", "delivered_at"), False, [
        (f"SELECT ['dairyco','farmfresh','grainworks','seaside'][i % 4 + 1] AS supplier, "
         "CAST(i // 4 % 6 + 1 AS INTEGER) AS week, "
         f"TIMESTAMP '{START} 06:00:00' + to_hours(CAST(i AS BIGINT)) AS delivered_at, i % 9 + 1 AS pallets "
         "FROM range(240) t(i)", True),
    ]),
}


# ---- local: write real partitioned Parquet, then read the footers like the dry run does -----------------------

def write_tables(root: Path) -> dict[str, Path]:
    import duckdb
    con = duckdb.connect()
    out = {}
    for name, (parts, _, _, loads) in TABLES.items():
        path = root / name
        for n, (select, with_cols) in enumerate(loads, 1):
            opts = f"FORMAT parquet, PARTITION_BY ({', '.join(parts)}), FILENAME_PATTERN 'load{n}_{{i}}'"
            if with_cols:
                opts += ", WRITE_PARTITION_COLUMNS true"
            if n > 1:
                opts += ", OVERWRITE_OR_IGNORE"
            con.execute(f"COPY ({select}) TO '{path}' ({opts})")
        out[name] = path
    return out


def dry_run_metrics(path: Path, partition_cols: tuple, row_tracking_on: bool) -> dict:
    """The dry run's metrics struct, from the files: a file is rewritten unless its footer has every partition
    column."""
    import pyarrow.parquet as pq
    total = rewrite = total_size = rewrite_size = rows = 0
    for f in sorted(path.rglob("*.parquet")):
        size = f.stat().st_size
        names = set(pq.read_schema(f).names)
        rows += pq.ParquetFile(f).metadata.num_rows
        total, total_size = total + 1, total_size + size
        if not set(partition_cols) <= names:
            rewrite, rewrite_size = rewrite + 1, rewrite_size + size
    return {"filesRewrite": {"numFiles": rewrite, "totalSize": rewrite_size},
            "filesTotal": {"numFiles": total, "totalSize": total_size},
            "rowTrackingBackfillNeeded": not row_tracking_on, "_rows": rows}


def plan(metrics: dict[str, dict], budget: int = BUDGET_FILES) -> dict:
    """Cheapest rewrite first; convert while the rewritten files fit the night's budget."""
    order = sorted(metrics, key=lambda t: (metrics[t]["filesRewrite"]["numFiles"], t))
    used, tonight, later = 0, [], []
    for t in order:
        n = metrics[t]["filesRewrite"]["numFiles"]
        if used + n <= budget:
            used += n
            tonight.append(t)
        else:
            later.append(t)
    return {"tonight": tonight, "later": later, "files_rewritten_tonight": used, "budget_files": budget}


def summarise() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        paths = write_tables(Path(tmp))
        metrics = {t: dry_run_metrics(paths[t], TABLES[t][0], TABLES[t][2]) for t in TABLES}
    p = plan(metrics)
    tables = {}
    for t, m in metrics.items():
        tables[t] = {"partitioned_by": list(TABLES[t][0]), "cluster_by": list(TABLES[t][1]), "rows": m["_rows"],
                     "files_total": m["filesTotal"]["numFiles"], "files_rewrite": m["filesRewrite"]["numFiles"],
                     "row_tracking_backfill_needed": m["rowTrackingBackfillNeeded"],
                     "decision": "convert tonight" if t in p["tonight"] else "convert in the weekend window"}
    return {"tables": tables, **p}


def headline(s: dict) -> str:
    t = s["tables"]
    return (f"Dry run before converting 3 partitioned tables to liquid clustering: rewrite "
            + ", ".join(f"{k} {v['files_rewrite']}/{v['files_total']} files" for k, v in t.items())
            + f"; convert {' + '.join(s['tonight'])} tonight ({s['files_rewritten_tonight']} of "
            f"{s['budget_files']} files), {' + '.join(s['later']) or 'nothing'} later")


# ---- Databricks SQL (cloud scenario) ----------------------------------------------------------------------------

CLOUD_TABLE = f"{CATALOG}.{SCHEMA}.pos_sales"
CLOUD_DAYS, CLOUD_STORES = 3, 4


def cloud_rows(day: int) -> list[tuple]:
    return [((START + timedelta(days=day)).isoformat(), f"chi0{s + 1}", round((day * 7 + s * 3) % 50 / 2 + 1, 2))
            for s in range(CLOUD_STORES)]


def cloud_sql() -> dict[str, object]:
    t = CLOUD_TABLE
    inserts = ["INSERT INTO {t} VALUES ".format(t=t) + ", ".join(f"(DATE'{d}', '{s}', {v})" for d, s, v in
                                                                  cloud_rows(day)) for day in range(CLOUD_DAYS)]
    return {
        "schema": f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.{SCHEMA} COMMENT 'cloud-microfeatures day 74 scratch'",
        "create": (f"CREATE TABLE {t} (sale_date DATE, store_id STRING, sales DOUBLE) "
                   "PARTITIONED BY (sale_date)"),
        "inserts": inserts,
        "detail": f"DESCRIBE DETAIL {t}",
        "version": f"SELECT max(version) AS v FROM (DESCRIBE HISTORY {t})",
        "dry_run": f"ALTER TABLE {t} REPLACE PARTITIONED BY WITH CLUSTER BY (store_id, sale_date) DRY RUN",
        "convert": f"ALTER TABLE {t} REPLACE PARTITIONED BY WITH CLUSTER BY (store_id, sale_date)",
        "count": f"SELECT count(*) AS n, round(sum(sales), 2) AS s FROM {t}",
        "drop": f"DROP SCHEMA IF EXISTS {CATALOG}.{SCHEMA} CASCADE",
    }


def expected_cloud() -> dict:
    rs = [r for d in range(CLOUD_DAYS) for r in cloud_rows(d)]
    return {"rows": len(rs), "sales": round(sum(r[2] for r in rs), 2)}


def parse_metrics(cols: list[str], data: list[list]) -> dict:
    """The dry run's one row: a `metrics` struct (JSON text in the Statement Execution API) or its fields as
    columns."""
    if not data:
        raise ValueError("dry run returned no row")
    row = dict(zip(cols, data[0]))
    m = row.get("metrics", row)
    if isinstance(m, str):
        m = json.loads(m)

    def pair(v):
        if isinstance(v, str):
            v = json.loads(v)
        return {"numFiles": int(v["numFiles"]), "totalSize": int(v["totalSize"])}
    back = m["rowTrackingBackfillNeeded"]
    return {"filesRewrite": pair(m["filesRewrite"]), "filesTotal": pair(m["filesTotal"]),
            "rowTrackingBackfillNeeded": back if isinstance(back, bool) else str(back).lower() == "true"}


def _detail(cols: list[str], data: list[list]) -> dict:
    d = dict(zip(cols, data[0]))

    def arr(v):
        if v is None:
            return []
        return json.loads(v) if isinstance(v, str) else list(v)
    return {"numFiles": int(d["numFiles"]), "sizeInBytes": int(d["sizeInBytes"]),
            "partitionColumns": arr(d.get("partitionColumns")), "clusteringColumns": arr(d.get("clusteringColumns"))}


def check_dry_run(m: dict, before: dict, after: dict, v_before: int, v_after: int) -> list[str]:
    errors = []
    if m["filesTotal"] != {"numFiles": before["numFiles"], "totalSize": before["sizeInBytes"]}:
        errors.append(f"filesTotal {m['filesTotal']} != DESCRIBE DETAIL numFiles {before['numFiles']}, sizeInBytes "
                      f"{before['sizeInBytes']}")
    if m["filesRewrite"] != m["filesTotal"]:
        errors.append(f"filesRewrite {m['filesRewrite']} should be every file (no file carries sale_date)")
    if v_after != v_before or after["partitionColumns"] != ["sale_date"] or after["clusteringColumns"]:
        errors.append(f"the dry run changed the table: version {v_before} -> {v_after}, partitionColumns "
                      f"{after['partitionColumns']}, clusteringColumns {after['clusteringColumns']}")
    return errors


# ---- Statement Execution API ------------------------------------------------------------------------------------

def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@(?!example\.)[\w-]+\.[\w.]+", "<user>", text)
    return re.sub(r"\b\d{7,}\b", "<id>", text).replace("\n", " ")


class Refused(Exception):
    pass


def _api(method: str, path: str, body: dict | None = None) -> dict:
    host = os.environ["DATABRICKS_HOST"].rstrip("/")
    if not host.startswith("https://"):
        host = "https://" + host
    req = urllib.request.Request(host + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {os.environ['DATABRICKS_TOKEN']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise Refused(f"{method} {path.split('?')[0]} {e.code}: {e.read()[:300].decode(errors='replace')}")


class Warehouse:
    def __init__(self, wh: str, api=_api):
        self.wh, self.api = wh, api

    def run(self, text: str, wait_polls: int = 60) -> tuple[list[str], list[list]]:
        res = self.api("POST", "/api/2.0/sql/statements",
                       {"warehouse_id": self.wh, "statement": text, "wait_timeout": "50s", "on_wait_timeout": "CONTINUE"})
        for _ in range(wait_polls):
            if res["status"]["state"] not in ("PENDING", "RUNNING"):
                break
            time.sleep(5)
            res = self.api("GET", f"/api/2.0/sql/statements/{res['statement_id']}")
        if res["status"]["state"] != "SUCCEEDED":
            msg = res["status"].get("error", {}).get("message", "")
            raise RuntimeError(f"{res['status']['state']}: {msg[:450]}")
        cols = [c["name"] for c in res.get("manifest", {}).get("schema", {}).get("columns", [])]
        return cols, res.get("result", {}).get("data_array", []) or []


def compute_refused(text: str) -> bool:
    t = text.lower()
    return ("feature_disabled" in t or "not active" in t or "cancelled" in t
            or "could not be processed by the warehouse" in t)


def not_available(text: str) -> bool:
    t = text.lower()
    return ("dry run" in t or "dry_run" in t or "replace partitioned" in t) and any(
        w in t for w in ("parse_syntax_error", "syntax error", "not supported", "unsupported", "not enabled"))


def run_databricks(api=_api) -> int:
    sql, exp = cloud_sql(), expected_cloud()
    step = "list SQL warehouses"
    try:
        whs = api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={TITLE}::no SQL warehouse in the workspace")
            return 1
        w = Warehouse(next((x for x in whs if x.get("enable_serverless_compute")), whs[0])["id"], api)
        step = "create the partitioned table"
        w.run(sql["schema"])
        try:
            w.run(sql["create"])
            for ins in sql["inserts"]:
                w.run(ins)
            before = _detail(*w.run(sql["detail"]))
            v_before = int(w.run(sql["version"])[1][0][0])
            step = "DRY RUN"
            t0 = time.time()
            m = parse_metrics(*w.run(sql["dry_run"]))
            secs = time.time() - t0
            after = _detail(*w.run(sql["detail"]))
            v_after = int(w.run(sql["version"])[1][0][0])
            errors = check_dry_run(m, before, after, v_before, v_after)
            if errors:
                print(f"::error title={TITLE} dry run::{'; '.join(errors)[:800]}")
                return 1
            print(f"::notice title={TITLE} dry run::{secs:.0f}s, table unchanged (version {v_before}): filesRewrite "
                  f"{m['filesRewrite']['numFiles']}/{m['filesTotal']['numFiles']} files, "
                  f"{m['filesRewrite']['totalSize']}/{m['filesTotal']['totalSize']} bytes, "
                  f"rowTrackingBackfillNeeded={m['rowTrackingBackfillNeeded']}")
            step = "convert"
            w.run(sql["convert"])
            conv = _detail(*w.run(sql["detail"]))
            n, s = w.run(sql["count"])[1][0]
            got = {"rows": int(n), "sales": round(float(s), 2)}
            if conv["partitionColumns"] or conv["clusteringColumns"] != ["store_id", "sale_date"] or got != exp:
                print(f"::error title={TITLE} conversion::partitionColumns {conv['partitionColumns']}, "
                      f"clusteringColumns {conv['clusteringColumns']}, rows {got} (expected {exp})")
                return 1
            print(f"::notice title={TITLE} conversion::now CLUSTER BY (store_id, sale_date), not partitioned; "
                  f"{got['rows']} rows and sales {got['sales']} equal local")
        finally:
            try:
                w.run(sql["drop"])
            except (Refused, RuntimeError) as e:
                print(f"::warning title={TITLE} cleanup::{_redact(str(e))[:300]}")
    except (Refused, RuntimeError, ValueError, KeyError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={TITLE}::the workspace refused ({msg[:300]}); the dry-run plan was checked "
                  "locally only")
            return 0
        if step in ("DRY RUN", "convert") and not_available(msg):
            print(f"::warning title={TITLE}::{step} is not available on this warehouse ({msg[:300]}); it needs "
                  "Databricks Runtime 19 / the current DBSQL channel. Local plan only")
            return 0
        print(f"::error title={TITLE} {step} failed::{msg[:700]}")
        return 1
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["--databricks"]:
        return run_databricks()
    if argv[:1] == ["--sql"]:
        s = cloud_sql()
        for k, v in s.items():
            for stmt in (v if isinstance(v, list) else [v]):
                print(f"-- {k}\n{stmt};")
        return 0
    s = summarise()
    s = {"engine": "DuckDB-written Hive-partitioned Parquet + pyarrow footer reads (local) / ALTER TABLE ... "
                   "REPLACE PARTITIONED BY WITH CLUSTER BY ... DRY RUN on a serverless SQL warehouse (cloud)",
         **s, "headline": headline(s)}
    (HERE / "result.json").write_text(json.dumps(s, indent=2) + "\n")
    print(json.dumps(s, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
