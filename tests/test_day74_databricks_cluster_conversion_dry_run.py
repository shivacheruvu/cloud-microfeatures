"""Day 74 Databricks: the local dry-run model reads real Hive-partitioned Parquet footers (a file is rewritten unless
it carries every partition column), the plan fits the budget cheapest-first, result.json is current, and the cloud
runner (against a fake Statement Execution API) passes a correct dry run + conversion, fails a dry run that changed
the table or miscounted files, and only warns when the workspace is refused. No credentials."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/databricks/day-74-cluster-conversion-dry-run"
spec = importlib.util.spec_from_file_location("conversion_plan74", FEATURE / "conversion_plan.py")
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)


def test_footer_model_and_plan(tmp_path):
    paths = cp.write_tables(tmp_path)
    m = {t: cp.dry_run_metrics(paths[t], cp.TABLES[t][0], cp.TABLES[t][2]) for t in cp.TABLES}
    assert m["pos_sales"]["filesRewrite"] == m["pos_sales"]["filesTotal"]
    assert m["pos_sales"]["filesTotal"]["numFiles"] == 30
    assert (m["store_inventory"]["filesRewrite"]["numFiles"], m["store_inventory"]["filesTotal"]["numFiles"]) == (6, 18)
    assert m["deliveries"]["filesRewrite"] == {"numFiles": 0, "totalSize": 0}
    assert m["deliveries"]["rowTrackingBackfillNeeded"] and not m["store_inventory"]["rowTrackingBackfillNeeded"]
    assert all(0 < x["filesRewrite"]["totalSize"] <= x["filesTotal"]["totalSize"] for t, x in m.items()
               if x["filesRewrite"]["numFiles"])
    p = cp.plan(m)
    assert p == {"tonight": ["deliveries", "store_inventory"], "later": ["pos_sales"],
                 "files_rewritten_tonight": 6, "budget_files": 20}
    assert cp.plan(m, budget=40)["later"] == []


def test_result_json_is_current():
    saved = json.loads((FEATURE / "result.json").read_text())
    s = cp.summarise()
    assert {k: saved[k] for k in s} == s and saved["headline"] == cp.headline(s)


def test_parse_metrics_shapes():
    nested = {"filesRewrite": {"numFiles": "3", "totalSize": "300"}, "filesTotal": {"numFiles": 3, "totalSize": 300},
              "rowTrackingBackfillNeeded": "true"}
    a = cp.parse_metrics(["metrics"], [[json.dumps(nested)]])
    b = cp.parse_metrics(["filesRewrite", "filesTotal", "rowTrackingBackfillNeeded"],
                         [[json.dumps(nested["filesRewrite"]), nested["filesTotal"], True]])
    assert a == b == {"filesRewrite": {"numFiles": 3, "totalSize": 300}, "filesTotal": {"numFiles": 3, "totalSize": 300},
                      "rowTrackingBackfillNeeded": True}


class FakeWorkspace:
    """Answers the statements run_databricks sends; knobs break one thing at a time."""

    def __init__(self, refuse=False, dry_run_changes=False, rewrite=None):
        self.refuse, self.changes, self.rewrite = refuse, dry_run_changes, rewrite
        self.version, self.part, self.clus, self.files, self.size = 0, ["sale_date"], [], 0, 0
        self.sent = []

    def __call__(self, method, path, body=None):
        if path == "/api/2.0/sql/warehouses":
            return {"warehouses": [{"id": "w1", "enable_serverless_compute": True}]}
        st = body["statement"]
        self.sent.append(st)
        if self.refuse and st.startswith("CREATE TABLE"):
            raise cp.Refused("POST /api/2.0/sql/statements 403: Organization x has been cancelled or is not active yet")
        cols, data = [], []
        if st.startswith("INSERT"):
            self.version += 1; self.files += 1; self.size += 1000
        elif st.startswith("DESCRIBE DETAIL"):
            cols = ["numFiles", "sizeInBytes", "partitionColumns", "clusteringColumns"]
            data = [[str(self.files), str(self.size), json.dumps(self.part), json.dumps(self.clus)]]
        elif "DESCRIBE HISTORY" in st:
            cols, data = ["v"], [[str(self.version)]]
        elif st.endswith("DRY RUN"):
            if self.changes:
                self.version += 1
            n = self.files if self.rewrite is None else self.rewrite
            cols = ["metrics"]
            data = [[json.dumps({"filesRewrite": {"numFiles": n, "totalSize": n * 1000},
                                 "filesTotal": {"numFiles": self.files, "totalSize": self.size},
                                 "rowTrackingBackfillNeeded": True})]]
        elif st.startswith("ALTER TABLE") and "REPLACE PARTITIONED BY" in st:
            self.version += 1; self.part, self.clus = [], ["store_id", "sale_date"]
        elif st.startswith("SELECT count"):
            e = cp.expected_cloud()
            cols, data = ["n", "s"], [[str(e["rows"]), str(e["sales"])]]
        return {"statement_id": "s", "status": {"state": "SUCCEEDED"},
                "manifest": {"schema": {"columns": [{"name": c} for c in cols]}}, "result": {"data_array": data}}


def test_cloud_runner(capsys):
    ok = FakeWorkspace()
    assert cp.run_databricks(ok) == 0 and ok.sent[-1].startswith("DROP SCHEMA")
    assert sum(s.startswith("INSERT") for s in ok.sent) == cp.CLOUD_DAYS
    assert cp.run_databricks(FakeWorkspace(dry_run_changes=True)) == 1
    assert cp.run_databricks(FakeWorkspace(rewrite=1)) == 1
    out = capsys.readouterr().out
    assert "::error" in out
    assert cp.run_databricks(FakeWorkspace(refuse=True)) == 0
    assert "::warning" in capsys.readouterr().out


def test_sql_mentions_dry_run():
    s = cp.cloud_sql()
    assert s["dry_run"].endswith("CLUSTER BY (store_id, sale_date) DRY RUN")
    assert s["convert"] == s["dry_run"].removesuffix(" DRY RUN")
    assert "PARTITIONED BY (sale_date)" in s["create"]
