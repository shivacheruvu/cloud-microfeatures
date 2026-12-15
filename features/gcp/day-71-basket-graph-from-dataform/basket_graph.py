"""Day 71 Google Cloud: a frequently-bought-together property graph defined in a Dataform workflow (graph.yaml).

Local (no credentials): reads the Dataform project in ./dataform, works out the graph Dataform must compile from
definitions/graph.yaml (node and edge tables, keys, source/destination references, upstream dependencies, job labels),
runs the two graph questions as plain joins in DuckDB over the same fixture rows, and writes result.json.

Cloud helpers (used by cloud.sh around `dataform compile` / `dataform run`):
  --check-compiled compiled.json   the real Dataform CLI's compiled property graph equals the local plan
  --sql QUESTION DATASET           the GQL (GRAPH_TABLE) query for QUESTION against the deployed graph
  --check-rows QUESTION out.json   BigQuery's graph answer equals the DuckDB answer
  --sql-flat / --check-flat        fallback: the GQL statement form (MATCH ... RETURN) with flat rows, grouped here
  --check-graphs graphs.json       INFORMATION_SCHEMA.PROPERTY_GRAPHS lists the graph
Results are GitHub annotations; nothing identifying (project, job IDs) is printed.
"""
import json
import re
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
PROJECT = HERE / "dataform"
TABLES = ["stores", "products", "baskets", "basket_lines"]

QUESTIONS = {
    # frequently bought together: product pairs that share a basket, counted by distinct baskets
    "pairs": {
        "gql": """
SELECT product_a, product_b, COUNT(DISTINCT basket) AS baskets
FROM GRAPH_TABLE(`{graph}`
  MATCH (p1:Product)<-[:of_product]-(:Line)-[:in_basket]->(b:Basket)<-[:in_basket]-(:Line)-[:of_product]->(p2:Product)
  WHERE p1.product_id < p2.product_id
  COLUMNS (p1.product_id AS product_a, p2.product_id AS product_b, b.basket_id AS basket)
)
GROUP BY product_a, product_b
ORDER BY baskets DESC, product_a, product_b""",
        "duckdb": """
SELECT l1.product_id AS product_a, l2.product_id AS product_b, COUNT(DISTINCT l1.basket_id) AS baskets
FROM basket_lines l1 JOIN basket_lines l2 ON l1.basket_id = l2.basket_id AND l1.product_id < l2.product_id
GROUP BY 1, 2
ORDER BY baskets DESC, product_a, product_b""",
        "key": ["product_a", "product_b"],
        # fallback: the GQL statement form (as on day 20), flat rows aggregated here
        "flat": """
GRAPH `{graph}`
MATCH (p1:Product)<-[:of_product]-(l1:Line)-[:in_basket]->(b:Basket)<-[:in_basket]-(l2:Line)-[:of_product]->(p2:Product)
WHERE p1.product_id < p2.product_id
RETURN p1.product_id AS product_a, p2.product_id AS product_b, b.basket_id AS basket, l1.line_id AS line_a,
       l2.line_id AS line_b""",
    },
    # store reach: units and baskets per store and aisle, walking Store <- Basket <- Line -> Product
    "store_aisle": {
        "gql": """
SELECT store_name, aisle, SUM(qty) AS units, COUNT(DISTINCT basket) AS baskets
FROM GRAPH_TABLE(`{graph}`
  MATCH (s:Store)<-[:at_store]-(b:Basket)<-[:in_basket]-(l:Line)-[:of_product]->(p:Product)
  COLUMNS (s.store_name AS store_name, p.aisle AS aisle, l.qty AS qty, b.basket_id AS basket)
)
GROUP BY store_name, aisle
ORDER BY store_name, aisle""",
        "duckdb": """
SELECT s.store_name, p.aisle, SUM(l.qty) AS units, COUNT(DISTINCT b.basket_id) AS baskets
FROM basket_lines l JOIN baskets b USING (basket_id) JOIN stores s USING (store_id) JOIN products p USING (product_id)
GROUP BY 1, 2
ORDER BY store_name, aisle""",
        "key": ["store_name", "aisle"],
        "flat": """
GRAPH `{graph}`
MATCH (s:Store)<-[:at_store]-(b:Basket)<-[:in_basket]-(l:Line)-[:of_product]->(p:Product)
RETURN s.store_name AS store_name, p.aisle AS aisle, l.line_id AS line_id, l.qty AS qty, b.basket_id AS basket""",
    },
}


def graph_yaml() -> dict:
    return yaml.safe_load((PROJECT / "definitions" / "graph.yaml").read_text())


def plan() -> dict:
    """The property graph Dataform must compile from graph.yaml, in a shape comparable with its compiled JSON."""
    g = graph_yaml()
    assert g["version"] == "0.2.0.dev0/google"
    (model,) = g["semantic_model"]  # exactly one graph per repository
    ents = {e["name"]: e for e in model["entities"]}
    nodes = [{"name": e["name"], "table": e["source"]["ref"], "keys": list(e["primary_key"])}
             for e in model["entities"]]
    edges = []
    for r in model.get("relationships", []):
        src, dst = ents[r["from"]], ents[r["to"]]
        # N:1 only; to_columns must be the target's primary key; the edge lives in the "from" entity's table
        assert list(r["to_columns"]) == list(dst["primary_key"]), r["name"]
        edges.append({"name": r["name"], "table": src["source"]["ref"], "keys": list(src["primary_key"]),
                      "source": {"node": r["from"], "edgeColumns": list(src["primary_key"]),
                                 "nodeColumns": list(src["primary_key"])},
                      "destination": {"node": r["to"], "edgeColumns": list(r["from_columns"]),
                                      "nodeColumns": list(r["to_columns"])}})
    return {"name": model["name"], "nodes": nodes, "edges": edges,
            "depends_on": sorted({e["source"]["ref"] for e in model["entities"]}),
            "job_labels": {k: str(v) for k, v in (g.get("job_labels") or {}).items()}}


def compiled_graph(compiled: dict) -> dict:
    """The same shape, read from `dataform compile --json` output."""
    (g,) = compiled["propertyGraphs"]
    return {"name": g["target"]["name"],
            "nodes": [{"name": n["name"], "table": n["dataSource"]["name"], "keys": n["keys"]} for n in g["nodes"]],
            "edges": [{"name": e["name"], "table": e["dataSource"]["name"], "keys": e["keys"],
                       "source": e["source"], "destination": e["destination"]} for e in g["edges"]],
            "depends_on": sorted(t["name"] for t in g["dependencyTargets"]),
            "job_labels": (g.get("actionDescriptor") or {}).get("jobLabels", {})}


def sqlx_body(name: str) -> str:
    text = (PROJECT / "definitions" / f"{name}.sqlx").read_text()
    return text[text.index("}") + 1:].strip()  # fixtures here have a flat config block and no ${ref()}


def duckdb_answers() -> dict:
    import duckdb
    con = duckdb.connect()
    for t in TABLES:
        con.execute(f"CREATE TABLE {t} AS {sqlx_body(t)}")
    out = {}
    for q, spec in QUESTIONS.items():
        cur = con.execute(spec["duckdb"])
        cols = [d[0] for d in cur.description]
        out[q] = [dict(zip(cols, (int(v) if isinstance(v, int) else v for v in row))) for row in cur.fetchall()]
    out["counts"] = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}
    return out


def summarise() -> dict:
    p, a = plan(), duckdb_answers()
    top = a["pairs"][0]
    return {
        "graph": p["name"],
        "nodes": {n["name"]: n["table"] for n in p["nodes"]},
        "edges": {e["name"]: f"{e['source']['node']} -> {e['destination']['node']}" for e in p["edges"]},
        "depends_on": p["depends_on"],
        "job_labels": p["job_labels"],
        "rows": a["counts"],
        "pairs_sharing_a_basket": len(a["pairs"]),
        "top_pair": top,
        "pairs_in_2_plus_baskets": [r for r in a["pairs"] if r["baskets"] >= 2],
        "store_aisle": a["store_aisle"],
    }


def _norm(rows, key):
    return sorted(({k: (int(v) if isinstance(v, str) and re.fullmatch(r"-?\d+", v) else v) for k, v in r.items()}
                   for r in rows), key=lambda r: [r[k] for k in key])


def check_compiled(path: str) -> int:
    got, want = compiled_graph(json.loads(Path(path).read_text())), plan()
    if got != want:
        diff = {k: {"compiled": got.get(k), "plan": want[k]} for k in want if got.get(k) != want[k]}
        print(f"::error title=Day 71: compiled graph differs from plan::{json.dumps(diff)[:800]}")
        return 1
    print(f"::notice title=Day 71: graph.yaml compiled::{len(got['nodes'])} node tables, {len(got['edges'])} edge "
          f"tables, runs after {len(got['depends_on'])} upstream tables, job labels {json.dumps(got['job_labels'])} "
          "= local plan")
    return 0


def check_rows(question: str, path: str, flat: bool = False) -> int:
    key = QUESTIONS[question]["key"]
    rows = json.loads(Path(path).read_text() or "[]")
    got = _norm(aggregate_flat(question, rows) if flat else rows, key)
    want = _norm(duckdb_answers()[question], key)
    if got != want:
        print(f"::error title=Day 71: {question} differs from local::bigquery {json.dumps(got)[:350]} "
              f"duckdb {json.dumps(want)[:350]}")
        return 1
    extra = ""
    if question == "pairs":
        top = max(want, key=lambda r: (r["baskets"], [-ord(c) for c in r["product_a"]]))
        extra = f"; top pair {top['product_a']} + {top['product_b']} in {top['baskets']} baskets"
    form = "GQL statement (MATCH ... RETURN), grouped locally" if flat else "GRAPH_TABLE"
    print(f"::notice title=Day 71: GQL {question}::{len(got)} rows from {form} = DuckDB{extra}")
    return 0


def aggregate_flat(question: str, rows: list[dict]) -> list[dict]:
    """GROUP BY in Python over the flat rows of the GQL statement form (duplicates from the path match collapse)."""
    groups: dict = {}
    if question == "pairs":
        for r in rows:
            groups.setdefault((r["product_a"], r["product_b"]), set()).add(r["basket"])
        return [{"product_a": a, "product_b": b, "baskets": len(v)} for (a, b), v in groups.items()]
    for r in rows:
        g = groups.setdefault((r["store_name"], r["aisle"]), {"lines": {}, "baskets": set()})
        g["lines"][r["line_id"]] = int(r["qty"])
        g["baskets"].add(r["basket"])
    return [{"store_name": s, "aisle": a, "units": sum(g["lines"].values()), "baskets": len(g["baskets"])}
            for (s, a), g in groups.items()]


def check_graphs(path: str) -> int:
    rows = json.loads(Path(path).read_text() or "[]")
    names = sorted(r.get("property_graph_name", "") for r in rows)
    if plan()["name"] not in names:
        print(f"::warning title=Day 71: PROPERTY_GRAPHS::graph not listed (saw {len(names)} graphs)")
        return 0
    print("::notice title=Day 71: PROPERTY_GRAPHS::the Dataform-created graph is listed in the dataset's "
          "INFORMATION_SCHEMA.PROPERTY_GRAPHS")
    return 0


def main(argv) -> int:
    if len(argv) > 2 and argv[1] == "--check-compiled":
        return check_compiled(argv[2])
    if len(argv) > 3 and argv[1] == "--sql":
        print(QUESTIONS[argv[2]]["gql"].format(graph=f"{argv[3]}.{plan()['name']}").strip())
        return 0
    if len(argv) > 3 and argv[1] == "--sql-flat":
        print(QUESTIONS[argv[2]]["flat"].format(graph=f"{argv[3]}.{plan()['name']}").strip())
        return 0
    if len(argv) > 3 and argv[1] == "--check-rows":
        return check_rows(argv[2], argv[3])
    if len(argv) > 3 and argv[1] == "--check-flat":
        return check_rows(argv[2], argv[3], flat=True)
    if len(argv) > 2 and argv[1] == "--check-graphs":
        return check_graphs(argv[2])
    out = {"engine": "graph.yaml plan + DuckDB joins (local) / Dataform CLI on BigQuery, GQL GRAPH_TABLE (cloud)",
           "dataform_core": "3.2.1", **summarise()}
    (HERE / "result.json").write_text(json.dumps(out, indent=2, default=str) + "\n")
    print(json.dumps({k: out[k] for k in ("graph", "pairs_sharing_a_basket", "top_pair")}, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
