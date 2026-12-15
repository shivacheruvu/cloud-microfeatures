# Day 71 · Google Cloud · A frequently-bought-together graph defined in a Dataform workflow

**New platform feature:** **Dataform workflow property graphs** (Preview): a `definitions/graph.yaml` in a Dataform
repository declares a BigQuery property graph (entities become node tables, N:1 relationships become edge tables).
Dataform compiles it into `CREATE OR REPLACE PROPERTY GRAPH` and runs it **after** the tables it references, because
`source.ref` makes them upstream dependencies. Announced in the
[Google Cloud release notes](https://docs.cloud.google.com/release-notes) on **2026-12-14** (Dataform: workflow
property graphs; BigQuery: pipeline property graphs). Reference:
[Create property graphs](https://docs.cloud.google.com/dataform/docs/create-property-graphs).

## What it does
A four-table Dataform pipeline (stores, products, 15 baskets, 27 basket lines from the Chicago pilot) plus one
[`graph.yaml`](dataform/definitions/graph.yaml):

| Graph element | From | Key |
|---|---|---|
| node `Store`, `Basket`, `Line`, `Product` | `stores`, `baskets`, `basket_lines`, `products` | each table's primary key |
| edge `at_store` (Basket -> Store) | `baskets` | `store_id` |
| edge `in_basket` (Line -> Basket) | `basket_lines` | `basket_id` |
| edge `of_product` (Line -> Product) | `basket_lines` | `product_id` |

The graph's BigQuery job carries `job_labels` from the YAML (`program`, `feature_day`, `team: merch`).

Two GQL questions run on the graph with `GRAPH_TABLE`:
- **Frequently bought together:** `(p1:Product)<-[:of_product]-(:Line)-[:in_basket]->(b:Basket)<-[:in_basket]-(:Line)-[:of_product]->(p2:Product)`,
  distinct baskets per pair.
- **Store reach:** `(s:Store)<-[:at_store]-(b:Basket)<-[:in_basket]-(l:Line)-[:of_product]->(p:Product)`, units and
  baskets per store and aisle.

[`basket_graph.py`](basket_graph.py) reads `graph.yaml` into a plan (nodes, edges with source/destination keys, the 4
upstream dependencies, job labels) and answers both questions with plain joins in DuckDB.

**Cloud:** [`cloud.sh`](cloud.sh) installs the open-source Dataform CLI 3.2.1 in GitHub Actions and
1. compiles the project: the compiled property graph must equal the plan (a real compile is kept in
   [`compiled_graph.json`](compiled_graph.json));
2. runs it into a short-lived dataset: 4 tables, then the graph; the graph must appear in the dataset's
   `INFORMATION_SCHEMA.PROPERTY_GRAPHS`;
3. runs both GQL questions: BigQuery's rows must equal DuckDB's. The dataset is deleted on exit.

## Why it matters
Until now a BigQuery graph sat outside the pipeline: someone ran the DDL by hand after the tables were rebuilt, and a
renamed column broke it silently. Declared in the Dataform repo, the graph is versioned, reviewed, rebuilt in the right
order on every run and labelled for chargeback like the rest of the pipeline.

## How to run
```bash
python features/gcp/day-71-basket-graph-from-dataform/basket_graph.py        # writes result.json
pytest -q tests/test_day71_gcp_dataform_property_graph.py
GCP_PROJECT_ID=... bash features/gcp/day-71-basket-graph-from-dataform/cloud.sh
```

## Cost
Four tiny CTAS jobs, one graph DDL job and three small queries. Each table a query touches is billed at the 10 MiB minimum, so a graph query costs about 40 MiB: under $0.01 per run.
The dataset is deleted at the end; tables would also expire after an hour.

## Result (local)
| Metric | Value |
|---|---|
| graph | `grocery_basket_graph`: 4 node tables, 3 edge tables, runs after 4 upstream tables |
| product pairs sharing a basket | 12 |
| top pair | **milk_1gal + spinach, 3 baskets** (the only pair in 2 or more) |
| store reach | 10 store-aisle rows, 69 units (Pilsen produce: 13 units in 4 baskets) |

**Cloud (2026-12-15 UTC, merge of #219):** compile equal to plan (4 node tables, 3 edge tables, 4 upstream
dependencies, job labels); `dataform run` built the 4 tables and **then created the property graph**, which is listed
in `INFORMATION_SCHEMA.PROPERTY_GRAPHS`. Both GQL questions failed, and the error text was hidden behind a `bq` Python
warning. **Fixed forward** (follow-up PR): warnings are stripped from error annotations. If `GRAPH_TABLE` is refused,
the run reports why and asks the same question in the GQL statement form (`GRAPH ... MATCH ... RETURN`, as on day 20),
grouping the flat rows locally. The result must still equal DuckDB.

**Second cloud run (merge of #220):** the error text then showed the real cause: **`Query exceeded limit for bytes
billed`**. A graph query reads all four tables, each billed at BigQuery's 10 MiB minimum, so the repo's usual 20 MiB
cap is too small. **Fixed forward:** the two graph queries get a 100 MiB cap (about $0.0006 each). The GQL
statement fallback stays in place.

**Third cloud run (merge of #221): ran end to end.** Compile = plan; `dataform run` built the 4 tables and the graph
(listed in `INFORMATION_SCHEMA.PROPERTY_GRAPHS`); both questions through **`GRAPH_TABLE`** equal DuckDB: 12 product
pairs (top milk_1gal + spinach, 3 baskets) and 10 store-aisle rows. The gcp job is green.
