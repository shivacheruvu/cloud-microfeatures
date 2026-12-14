# Day 70 · Google Cloud · A grocery-feeds data product built from custom catalog entries

**New platform feature:** **Knowledge Catalog data products can use entries in custom entry groups as data assets**.
Until now a data product's assets were BigQuery tables and datasets. Now catalog entries from *custom* entry groups
(custom entries and connector entries) can be assets too, so feeds that live outside BigQuery can be packaged, owned
and shared as one product. Announced in the
[Google Cloud release notes](https://docs.cloud.google.com/release-notes) (Knowledge Catalog) on **2026-12-10**.
References: [About data products](https://docs.cloud.google.com/knowledge-catalog/docs/data-products-overview),
[Create data products](https://docs.cloud.google.com/dataplex/docs/create-data-products),
[Manage entries and ingest custom sources](https://docs.cloud.google.com/dataplex/docs/ingest-custom-sources).

## What it does
Half of what the grocery pipelines read isn't a BigQuery table: scan files, Open Food Facts deltas, supplier price
books, planograms. [`data_product.py`](data_product.py) registers them as custom entries and packages them as one data
product, **Grocery supplier feeds** (`cmf-d70-grocery-supplier-feeds`, us-central1):

| Entry (custom entry group `cmf-d70-grocery-feeds`) | Source system | What it is |
|---|---|---|
| `anteater-scan-export` | ANTeater | Daily CSV of barcode scans per store |
| `off-daily-delta` | Open Food Facts | Products changed in the last 24 h (JSONL, ODbL) |
| `supplier-price-book` | Supplier EDI | Weekly cost price per supplier SKU |
| `store-planogram` | Space planning | Aisle and shelf position per product per store |

The local planner applies the documented rules and turns away two candidates: `pos-daily-sales` from the
`@bigquery` **system** entry group (only custom entry groups are allowed) and `eu-loyalty-feed` in europe-west1 (assets
must be in the data product's region). It also checks the ID pattern `^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$` and the
limits (10 assets per add, 50 per product): 4 assets, 1 add batch.

**Cloud:** [`cloud.sh`](cloud.sh) enables the Dataplex API if needed and, over the Dataplex REST API, creates the
entry type `cmf-d70-grocery-feed`, the custom entry group, the 4 entries, the data product (owner: the CI service
account) and its 4 data assets. Each asset's `resource` is the entry's IAM full resource name,
`//dataplex.googleapis.com/projects/…/locations/us-central1/entryGroups/cmf-d70-grocery-feeds/entries/<entry>`. The
project-ID form is tried first and the project-number form only if the first is refused; the run reports which one
was used. The listed assets and entries must equal the plan. Then everything is deleted (assets, product, entries,
group, type), also leftovers from an interrupted earlier run. Project IDs, numbers and emails are redacted from the
public log.

## Why it matters
A data product is how a team publishes "here is what you can rely on, who owns it, how to get access". If only
BigQuery tables qualify, the feeds upstream of BigQuery are invisible to consumers. With custom entries as assets,
the supplier feeds get one owner, one description and one place to request access, next to the tables built from them.

## How to run
```bash
python features/gcp/day-70-grocery-feeds-data-product/data_product.py --local   # writes result.json
pytest -q tests/test_day70_gcp_data_product_custom_entries.py
GCP_PROJECT_ID=... GCP_REGION=us-central1 bash features/gcp/day-70-grocery-feeds-data-product/cloud.sh
```

## Cost
Catalog metadata only (a few KB for a minute) and about 40 API calls: under $0.01. No BigQuery bytes, no storage.
Nothing is kept.

## Result (local)
4 custom entries become the 4 data assets of one data product in 1 add batch, with 0 BigQuery assets. Rejected: 1
system-entry-group candidate and 1 candidate in another region.

**Cloud, first run (2026-12-14 UTC, merge of #215): the data product worked, the check needed a fix.** The Dataplex
API accepted the entry type, the custom entry group, the 4 entries, the data product and the **4 data assets whose
`resource` is a custom entry**, and the listed assets equalled the plan. Two things the docs don't mention:
- the service gives a custom entry group **its own catalog entry**, `<group>_entry`, listed among the group's entries.
  The check had expected only the 4 feeds. It now leaves that entry out of the comparison and reports that it was seen.
- Dataplex has a **per-minute, per-user, per-region request quota**. The cleanup ran into it (429) and may have left
  objects behind. The client now backs off on 429 (15 s, 30 s, …), polls long-running operations less often, and the
  next run deletes leftovers first.

**Cloud (2026-12-14 UTC, merge of #216): ran end to end.** The 4 custom entries became the 4 data assets of the data
product (the project-ID form of the entry's full resource name was accepted), 0 BigQuery assets, equal to the plan. The
group's own entry was listed and left out of the comparison, no quota retries were needed, and everything was deleted.
