# Day 55 · Google Cloud · Shopping-list lines to store aisles with AI.CLASSIFY in optimized mode

**New platform feature:** **optimized mode for `AI.CLASSIFY`** (`optimization_mode => 'MINIMIZE_COST'`, GA,
**2026-11-17**). In `MINIMIZE_COST` mode BigQuery answers most rows with a local, distilled model and sends only the
rest to Gemini, which cuts latency and cost; `MAXIMIZE_QUALITY` sends every row to Gemini. From the
[BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes) (November 17, 2026: optimized mode
and multi-label for `AI.IF` / `AI.CLASSIFY`). Day 47 shipped multi-label `AI.CLASSIFY` and day 54 optimized `AI.IF`;
this is the last part of that entry. The argument and its two values come from the
[BigQuery DataFrames source](https://github.com/googleapis/python-bigquery-dataframes)
(`bigframes.bigquery.ai.classify(optimization_mode="minimize_cost" | "maximize_quality")`, upper-cased into the SQL
argument, as `ai.if_()` does), because the reference page couldn't be read from the build session.

## What it does
40 free-text lines from a Thanksgiving shopping list ([`data/shopping_list.csv`](data/shopping_list.csv)) go to one of
8 aisles: produce, dairy_eggs, meat_seafood, bakery, frozen, pantry, beverages, household. The list has the pairs a
word lookup trips on: a frozen whole turkey (frozen) and ground turkey (meat), fresh sage (produce) and dried sage
(pantry), fresh and frozen green beans, fresh cranberries and canned cranberry sauce, canned pumpkin, a bakery pumpkin
pie and a frozen pie crust, a foil roasting pan, AA batteries for the thermometer. One query asks both ways:

```sql
SELECT line_no,
       AI.CLASSIFY(CONCAT('Grocery shopping-list line: ', line),
                   categories => [('produce', 'fresh, unprocessed fruit, vegetables and fresh herbs'), ...],
                   optimization_mode => 'MINIMIZE_COST')    AS cost,
       AI.CLASSIFY(..., optimization_mode => 'MAXIMIZE_QUALITY') AS quality
FROM UNNEST([...40 lines...])
```

Nothing is created. [`aisles.py`](aisles.py) holds the aisle definitions, the answer key, the SQL and the check.
`cloud.sh` tries three call forms and names the one BigQuery accepts: (1) both modes side by side with
(label, description) categories (the form day 47 ran with), (2) `MINIMIZE_COST` only, (3) `MINIMIZE_COST` only with
plain labels and the definitions in the input. `max_error_ratio` is left out: not supported with `MINIMIZE_COST`.

The local baseline is a generic word-to-aisle lookup (turkey -> meat, pumpkin -> produce, pie -> bakery, frozen ->
frozen, ...; the first word found wins), fixed up front and not tuned to these lines.

**Must hold** (else the cloud run fails): 40 rows; every `MINIMIZE_COST` answer is one of the 8 aisles, at most 4
NULLs. **Reported:** accuracy of each mode, the lines each got wrong (`line:answer`), and how often the two modes agree.
`MINIMIZE_COST` accuracy under 0.85 is a warning.

## Why it matters
Sorting a shopping list by aisle (or a product feed by department) is a bulk, mostly easy classification: thousands of
rows, few real judgment calls. Optimized mode is the same function with one more argument; running both modes on the
same rows shows what the cheaper path changes before a list app or a catalog job switches to it.

## How to run
```bash
python features/gcp/day-55-list-aisles-classify-optimized/aisles.py          # answer key + baseline, writes result.json
python features/gcp/day-55-list-aisles-classify-optimized/aisles.py --sql 1  # the BigQuery SQL (call form 1)
pytest -q tests/test_day55_gcp_ai_classify_optimized.py                      # no credentials needed
bash features/gcp/day-55-list-aisles-classify-optimized/cloud.sh             # GitHub Actions (keyless)
```

## Cost
One query, 0 bytes scanned; at most 80 short Gemini calls (40 lines x 2 modes; `MINIMIZE_COST` should send fewer)
through the Vertex AI API: well under one cent of free-trial credit per run. Nothing to clean up.

## Result
Local: 40 lines over 8 aisles (3 to 8 per aisle). The word lookup gets **29 of 40** (accuracy 0.725): it sends the
frozen turkey to meat, canned pumpkin, the bakery pumpkin pie, cranberry sauce, sparkling cider, dried sage and french fried onions to
produce, chicken broth to meat, the frozen pie crust to bakery and frozen shrimp to household ("bag"), and misses
"sweet potatoes" altogether. The cloud run reports both AI.CLASSIFY modes against the key. Numbers in
[`result.json`](result.json).

**Cloud run (2026-11-28, first run after the merge):** call form 1 (both modes side by side, categories with
descriptions) was accepted. `MINIMIZE_COST` put **40 of 40** lines in the right aisle (no NULLs), and so did
`MAXIMIZE_QUALITY`; **the two modes agreed on all 40**, including every pair the word lookup got wrong (frozen vs
ground turkey, fresh vs dried sage, canned pumpkin, the frozen pie crust, the bag of frozen shrimp). The query doesn't
report how many rows the distilled model answered locally, so the saving itself isn't measured here.
