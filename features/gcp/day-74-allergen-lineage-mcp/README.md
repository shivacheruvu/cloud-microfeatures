# Day 74 · Google Cloud · Ask the lineage MCP server where a sesame recipe change flowed

**New platform feature:** **Data lineage remote MCP server** (Knowledge Catalog, GA): a Google-hosted MCP endpoint,
`https://datalineage.googleapis.com/mcp` (or `https://REGION-datalineage.googleapis.com/mcp`), that comes with the Data
Lineage API and gives any MCP client two tools: `search_lineage` (a multi-location lineage walk) and `list_runs`. It
uses IAM (`roles/mcp.toolUser` + `roles/datalineage.viewer`) and the stateless MCP protocol `2026-07-28`. Announced in
the [Google Cloud release notes](https://docs.cloud.google.com/release-notes) on **2026-12-17**. Reference:
[Use the data lineage remote MCP server](https://docs.cloud.google.com/knowledge-catalog/docs/use-lineage-mcp).

## Why it matters
The bakery supplier adds sesame to the brioche bun. Before the allergen labels and the online "no sesame" filter are
right again, someone has to know every table the supplier spec flows into, and that lineage lives in two locations.
With the MCP server, an agent (Gemini CLI, Claude, a store-ops bot) gets that answer from one tool call, governed by
IAM, with no custom API wrapper to build or host.

| Process (custom lineage) | Location | Links |
|---|---|---|
| recipe sync | us-central1 | supplier_spec_feed → recipe_master → nutrition_facts |
| shelf label print | us-central1 | nutrition_facts → shelf_labels, recipe_master → shelf_labels |
| produce price sync (unrelated) | us-central1 | produce_cost_feed → price_book |
| online catalog | us | recipe_master, nutrition_facts → online_catalog → allergen_filter_index |

## Result
| Question (MCP tool) | Answer (local walk = cloud) |
|---|---|
| `search_lineage` downstream of `supplier_spec_feed` over us + us-central1 | **7 links, 5 tables to re-check**, depth 3: recipe_master, nutrition_facts, shelf_labels, online_catalog, allergen_filter_index |
| the same over us-central1 only | 4 links, 3 tables; **misses** online_catalog and allergen_filter_index |
| processes on the path (`X-Goog-FieldMask: links,links.processes.process,unreachable`) | local: recipe sync, shelf label print, online catalog (not produce price sync); the cloud reply carried no process display names, only resource names |
| `list_runs` for shelf label print on the global endpoint with `Mcp-Param-Region: us-central1` | 1 run |
| the same without the header | refused: the process is regional (documented) |

**Cloud run (2026-12-17, after #233): passed.** `tools/list` returned `list_runs` and `search_lineage`; both searches
and `list_runs` equal local, depths included; `list_runs` without `Mcp-Param-Region` was refused as documented.

## How it works
[`allergen_lineage_mcp.py`](allergen_lineage_mcp.py) writes the lineage with the Data Lineage REST API (processes,
runs, lineage events; no table has to exist), then speaks plain JSON-RPC to the MCP endpoint, the way any MCP client
does: `tools/list` (no auth needed), then `tools/call` with an OAuth access token. Argument names follow the tool's
`inputSchema` (camelCase or snake_case); replies may be JSON or server-sent events. The search lists `global` (the endpoint's own location) next to us and
us-central1: the server refuses a `parent` outside the searched locations (found on the first cloud run, 2026-12-17).
If the stateless protocol isn't
accepted it falls back to an `initialize` handshake with `Mcp-Session-Id`.

```bash
python features/gcp/day-74-allergen-lineage-mcp/allergen_lineage_mcp.py   # local walk, writes result.json
python -m pytest tests/test_day74_gcp_lineage_mcp.py                      # fake lineage + MCP server, no credentials
bash features/gcp/day-74-allergen-lineage-mcp/cloud.sh                    # GitHub Actions (keyless)
```

## Cost
$0: lineage metadata and MCP calls only (about 30 requests), no query, no storage. Everything written is deleted.
