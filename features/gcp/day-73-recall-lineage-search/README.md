# Day 73 · Google Cloud · A supplier-lot recall traced across three locations in one lineage search

**New platform feature:** **multi-region lineage search** (`searchLineageStreaming`, Data Lineage API, GA): one
streamed request walks lineage breadth-first across every location you list (up to 100 levels), reports each link's
depth and location, and lists any location it couldn't reach. Before, lineage could only be searched one location
at a time (`searchLinks` per region per graph layer, merged by the client). Announced in the
[Knowledge Catalog release notes](https://docs.cloud.google.com/dataplex/docs/release-notes) on **2026-12-11**.
References: [Search multi-region lineage using server-side automation](https://docs.cloud.google.com/knowledge-catalog/docs/search-lineage-streaming-api),
[About multi-region lineage search](https://docs.cloud.google.com/knowledge-catalog/docs/multi-region-lineage-overview).

## What it does
Supplier lot L-4471 (romaine) is recalled. Lineage lives where each process ran:

| Location | Process | Links |
|---|---|---|
| us-east1 | east DC receiving | supplier_lot_feed → dc_east_receipts |
| us-central1 | central DC receiving | supplier_lot_feed → dc_central_receipts → store_stock_chi |
| us-central1 | central bakery (unrelated) | flour_lot_feed → bakery_production |
| us (multi-region) | store sales | dc_east_receipts → store_stock_nyc → pos_sales_nyc → recall_notice_list; store_stock_chi → pos_sales_chi → recall_notice_list |

[`recall_lineage.py`](recall_lineage.py) writes this as custom lineage (Data Lineage API: one process, run and lineage
event per row, 9 links, entity names `bigquery:<project>.cmf_d73_recall.<table>`; no table has to exist) and runs
three searches:

1. **recall downstream, all three locations**: from `supplier_lot_feed`;
2. **the same, us-central1 only**: what a single-region search sees;
3. **NYC sales upstream, all three locations**: from `pos_sales_nyc` back to the lot.

**Local:** a breadth-first walk over the same links, restricted to the listed locations, gives the links each search
must return. **Cloud:** [`cloud.sh`](cloud.sh) (GitHub Actions, keyless) enables the Data Lineage API if needed,
deletes leftovers, writes the lineage, runs the three searches (retrying for up to 4 minutes while new links become
searchable) and requires each to return exactly the local links; depths and unreachable locations are reported. The
processes, with their runs and events, are deleted at the end. The test runs the whole cloud flow against a fake Data
Lineage server.

## Why it matters
A recall has to reach every table the lot touched, and grocery pipelines don't stay in one region: DCs, stores and
the customer-notice list land in different locations. A one-region lineage search answers with a confident partial
graph. The streaming search gets the whole trace in one call and says which locations it couldn't reach.

## How to run
```bash
python features/gcp/day-73-recall-lineage-search/recall_lineage.py   # local walk, writes result.json
pytest -q tests/test_day73_gcp_multi_region_lineage_search.py
GCP_PROJECT_ID=... bash features/gcp/day-73-recall-lineage-search/cloud.sh   # needs gcloud auth (lineage producer + viewer)
```

## Cost
Lineage metadata only, about 25 Data Lineage API calls: $0. Nothing is kept.

## Result (local walk)
| Search | Locations | Links | Max depth | Tables reached |
|---|---|---|---|---|
| recall downstream | us, us-central1, us-east1 | **8** | 4 | **7**: both DC receipts, both store stocks, both POS sales, recall_notice_list |
| recall downstream | us-central1 only | 2 | 2 | 2: dc_central_receipts, store_stock_chi |
| NYC sales upstream | us, us-central1, us-east1 | 3 | 3 | store_stock_nyc, dc_east_receipts, supplier_lot_feed |

The single-region search misses 5 of 7 affected tables, including the recall notice list. The bakery chain never
shows up. Numbers in [`result.json`](result.json).

**Cloud (third run, after #229):** all three searches returned exactly the local links, with the same depths: 8
links across us, us-central1 and us-east1 down to recall_notice_list, 2 for us-central1 alone, and 3 upstream of
pos_sales_nyc. All 4 processes were deleted. Note: the request's own location (`parent`) must be one of the
searched locations.
