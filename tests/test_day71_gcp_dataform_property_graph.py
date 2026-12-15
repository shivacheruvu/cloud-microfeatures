"""Day 71 Google Cloud: a property graph defined in a Dataform workflow (graph.yaml). The plan read from graph.yaml
matches a compiled-JSON fixture in Dataform's shape, result.json is current, and the cloud checks pass or fail as they
should on BigQuery-style (string) rows. No credentials, no network."""
import importlib.util
import json
from pathlib import Path

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-71-basket-graph-from-dataform"
spec = importlib.util.spec_from_file_location("day71_graph", FEATURE / "basket_graph.py")
bg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bg)
RESULT = json.loads((FEATURE / "result.json").read_text())


def test_result_is_current_and_headlines():
    assert {k: v for k, v in RESULT.items() if k not in ("engine", "dataform_core")} == \
        json.loads(json.dumps(bg.summarise(), default=str))
    assert RESULT["rows"] == {"stores": 3, "products": 10, "baskets": 15, "basket_lines": 27}
    assert RESULT["top_pair"] == {"product_a": "milk_1gal", "product_b": "spinach", "baskets": 3}
    assert RESULT["pairs_sharing_a_basket"] == 12
    assert sum(r["units"] for r in RESULT["store_aisle"]) == 69


def test_plan_follows_the_documented_rules():
    p = bg.plan()
    assert [n["name"] for n in p["nodes"]] == ["Store", "Basket", "Line", "Product"]
    assert p["depends_on"] == sorted(bg.TABLES)  # source.ref makes every table an upstream dependency
    e = {x["name"]: x for x in p["edges"]}
    assert e["in_basket"]["table"] == "basket_lines" and e["in_basket"]["keys"] == ["line_id"]
    assert e["at_store"]["destination"] == {"node": "Store", "edgeColumns": ["store_id"], "nodeColumns": ["store_id"]}
    assert p["job_labels"]["feature_day"] == "71"


def _compiled_fixture():
    """What `dataform compile --json` (CLI 3.2.1) emits for this project, built in its shape from the plan."""
    p = bg.plan()
    t = lambda n: {"schema": "grocery_graph", "name": n, "database": "grocery-demo"}  # noqa: E731
    return {"propertyGraphs": [{
        "target": t(p["name"]),
        "dependencyTargets": [t(n) for n in ["stores", "baskets", "basket_lines", "products"]],
        "nodes": [{"name": n["name"], "dataSource": t(n["table"]), "keys": n["keys"]} for n in p["nodes"]],
        "edges": [{"name": x["name"], "dataSource": t(x["table"]), "keys": x["keys"], "source": x["source"],
                   "destination": x["destination"]} for x in p["edges"]],
        "actionDescriptor": {"jobLabels": p["job_labels"]}}]}


def test_check_compiled(tmp_path, capsys):
    f = tmp_path / "c.json"
    f.write_text(json.dumps(_compiled_fixture()))
    assert bg.main(["x", "--check-compiled", str(f)]) == 0
    bad = _compiled_fixture()
    bad["propertyGraphs"][0]["edges"].pop()
    f.write_text(json.dumps(bad))
    assert bg.main(["x", "--check-compiled", str(f)]) == 1
    assert "::error title=Day 71: compiled graph differs" in capsys.readouterr().out


def test_check_rows_accepts_bigquery_strings_in_any_order(tmp_path, capsys):
    want = bg.duckdb_answers()["pairs"]
    rows = [{k: str(v) for k, v in r.items()} for r in reversed(want)]
    f = tmp_path / "o.json"
    f.write_text(json.dumps(rows))
    assert bg.main(["x", "--check-rows", "pairs", str(f)]) == 0
    assert "top pair milk_1gal + spinach in 3 baskets" in capsys.readouterr().out
    rows[0]["baskets"] = "9"
    f.write_text(json.dumps(rows))
    assert bg.main(["x", "--check-rows", "pairs", str(f)]) == 1


def test_gql_targets_the_graph_with_graph_table(capsys):
    bg.main(["x", "--sql", "store_aisle", "proj.ds"])
    sql = capsys.readouterr().out
    assert "GRAPH_TABLE(`proj.ds.grocery_basket_graph`" in sql
    assert "(s:Store)<-[:at_store]-(b:Basket)<-[:in_basket]-(l:Line)-[:of_product]->(p:Product)" in sql


def test_check_graphs(tmp_path, capsys):
    f = tmp_path / "g.json"
    f.write_text(json.dumps([{"property_graph_name": "grocery_basket_graph"}]))
    assert bg.main(["x", "--check-graphs", str(f)]) == 0
    assert "::notice title=Day 71: PROPERTY_GRAPHS" in capsys.readouterr().out


def test_real_cli_output_equals_plan(capsys):
    """compiled_graph.json is the propertyGraphs part of a real `dataform compile --json` (CLI 3.2.1) of ./dataform."""
    assert bg.main(["x", "--check-compiled", str(FEATURE / "compiled_graph.json")]) == 0
    body = json.loads((FEATURE / "compiled_graph.json").read_text())["propertyGraphs"][0]["graphBody"]
    assert body.count(" AS ") == 7 and "NO PROPERTIES" in body


def _flat_rows():
    """What the GQL statement form returns, built with DuckDB joins (bq returns every value as a string)."""
    import duckdb
    con = duckdb.connect()
    for t in bg.TABLES:
        con.execute(f"CREATE TABLE {t} AS {bg.sqlx_body(t)}")
    q = {"pairs": """SELECT l1.product_id product_a, l2.product_id product_b, l1.basket_id basket, l1.line_id line_a,
                       l2.line_id line_b FROM basket_lines l1 JOIN basket_lines l2
                       ON l1.basket_id = l2.basket_id AND l1.product_id < l2.product_id""",
         "store_aisle": """SELECT s.store_name, p.aisle, l.line_id, l.qty, b.basket_id basket FROM basket_lines l
                       JOIN baskets b USING (basket_id) JOIN stores s USING (store_id) JOIN products p USING (product_id)"""}
    out = {}
    for k, sql in q.items():
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        out[k] = [{c: str(v) for c, v in zip(cols, r)} for r in cur.fetchall()]
    return out


def test_flat_fallback_equals_duckdb(tmp_path, capsys):
    for q, rows in _flat_rows().items():
        f = tmp_path / f"{q}.json"
        f.write_text(json.dumps(rows + rows[:2]))  # duplicate path matches collapse
        assert bg.main(["x", "--check-flat", q, str(f)]) == 0
    assert "GQL statement (MATCH ... RETURN), grouped locally" in capsys.readouterr().out
    bg.main(["x", "--sql-flat", "pairs", "proj.ds"])
    assert capsys.readouterr().out.startswith("GRAPH `proj.ds.grocery_basket_graph`")
