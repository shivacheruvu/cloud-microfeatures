# Day 72 · Google Cloud · Which feeds build the margin report? A custom "feeds-into" link type in Knowledge Catalog

**New platform feature:** **entry link types and entry links** (GA): besides the system link types (`synonym`,
`related`, `definition`, `schema-join`), you can define your own relationship templates. They can be **directed**
(source → target) or undirected, each side can be limited to allowed entry types, and you connect catalog entries
with them. Announced in the [Knowledge Catalog release notes](https://docs.cloud.google.com/dataplex/docs/release-notes)
on **2026-11-30**. References: [Create and manage entry link types](https://docs.cloud.google.com/knowledge-catalog/docs/manage-entry-link-types),
[About entry link types and entry links](https://docs.cloud.google.com/knowledge-catalog/docs/entries-relationship),
[EntryLink REST resource](https://docs.cloud.google.com/knowledge-catalog/docs/reference/rest/v1/projects.locations.entryGroups.entryLinks).

## What it does
Day 70 catalogued the grocery feeds that aren't BigQuery tables. Today's question is what each report is built from.
[`feed_links.py`](feed_links.py) defines one directed link type, **`cmf-d72-feeds-into`**. Its source side allows only
the `cmf-d72-grocery-feed` entry type, and its target side allows any type. Four links connect 4 feed entries and 2
report entries in the custom entry group `cmf-d72-grocery-catalog` (us-central1):

| Link | Source (feed) | Target |
|---|---|---|
| `scans-to-replenishment` | ANTeater scan export | Store replenishment orders (report) |
| `planogram-to-replenishment` | Store planogram | Store replenishment orders (report) |
| `price-book-to-margin` | Supplier price book | Weekly category margin report (report) |
| `off-to-price-book` | Open Food Facts daily delta | Supplier price book (feed) |

Walking the links backwards from a report gives everything it depends on:

| Report | Upstream feeds |
|---|---|
| margin-report | supplier-price-book, **off-daily-delta** (2 hops, via the price book) |
| replenishment-orders | anteater-scan-export, store-planogram |

The planner also applies the documented rules and turns away two links. `margin-to-replenishment` has a report as its
source, which the link type doesn't allow. `price-book-to-itself` is refused because an entry can't link to itself.

## Why it matters
When the Open Food Facts delta breaks, the catalog can now answer "which reports are affected?", including through the
price book. This works for feeds that never touch BigQuery, so there is no automatic lineage for them. The link type
also keeps the relationship clean: nobody can record a report as "feeding" something.

## How to run
```bash
python features/gcp/day-72-feed-links/feed_links.py --local   # writes result.json
pytest -q tests/test_day72_gcp_entry_link_type.py
```
The test also runs the cloud flow against a fake Dataplex server that enforces the documented rules. It covers the
link type body (`directed.source.allowedTypes.names`, `directed.target.allowAllTypes`), the links (one `SOURCE` and one
`TARGET` reference, created in the source entry's group), the comparison, deleting a link type together with its
links, and full cleanup, including a leftover from an interrupted run.

**Cloud:** [`cloud.sh`](cloud.sh) (GitHub Actions, keyless) enables the Dataplex API if needed and creates the two
entry types, the entry group, the 6 entries, the link type and the 4 links over the Dataplex REST API. It reads every
link back and requires the source/target pairs and both upstream walks to equal the plan. It then tries the two
refused links and reports the outcome without comparing it, because the docs don't give those error codes. It
deletes the link type, reports how many of its links can still be read, and deletes everything else.

## Cost
Catalog metadata only (about 40 API calls). Knowledge Catalog CRUD calls have no separate charge. Nothing is kept. $0.

## Result
Local plan: 6 entries (4 feeds, 2 reports), 4 links. The margin report depends on 2 feeds, one of them two hops back.
Replenishment depends on 2 feeds. 2 candidate links are refused by the rules. Numbers in [`result.json`](result.json).

**Cloud (daily run, 2026-12-16):** matched the plan. The 4 links read back and the upstream walks equal local, both
rule-breaking links were refused with 400, and 0 of 4 links were still readable once the link type's delete finished.
Everything was deleted.
