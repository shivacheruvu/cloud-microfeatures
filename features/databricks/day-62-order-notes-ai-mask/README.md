# Day 62 · Databricks · Delivery notes for the fulfilment vendor, customer details masked with ai_mask 2.0

**New platform feature:** **`ai_mask` version 2.0 signature** (Beta, Databricks platform release notes,
**2026-11-23**): "takes a list of system-defined classifiers and masks sensitive data with a Databricks-built detection
model", opted into with `options => map('version', '2.0')`. From the
[November 2026 release notes](https://docs.databricks.com/aws/en/release-notes/product/2026/november); docs:
[ai_mask function](https://docs.databricks.com/aws/en/sql/language-manual/functions/ai_mask). Version 2.0 returns a
VARIANT (`response`, `metadata.version`, `error_message`) and writes the classifier into the placeholder (`[NAME]`,
`[PHONE_NUMBER_1]`), where version 1.0 wrote `[MASKED]` for everything.

## What it does
Customers type delivery notes at checkout. The fulfilment vendor needs the instructions ("the oat milk", "side door"),
not the customer. One SQL statement masks all 12 notes:

```sql
SELECT id, to_json(ai_mask(note, array('NAME', 'EMAIL_ADDRESS', 'PHONE_NUMBER', 'STREET_ADDRESS'),
                           options => map('version', '2.0'))) AS masked
FROM VALUES (1, 'Leave at side door. Call Maria Lopez at 312-555-0147 if the oat milk is out.'), ... AS t(id, note)
```

[`data/order_notes.json`](data/order_notes.json) holds 12 synthetic notes (fictional names, 555 phone numbers,
example.com addresses; no real personal data), each with its hand-labelled values (18 in all:
6 NAME, 3 EMAIL_ADDRESS, 6 PHONE_NUMBER, 3 STREET_ADDRESS; two notes have none) and the grocery words that must
survive. [`mask_notes.py`](mask_notes.py):

- **locally**, applies the documented placeholder rules to the labels (the expected text below), and runs the
  pipeline's **release guard**, a regex for emails and phone numbers: it fires on 6 raw notes and on
  0 masked ones;
- **in the cloud** (`cloud.sh`, Statement Execution API on the serverless SQL warehouse), requires 12 rows, each with a
  response, no `error_message` and `metadata.version` 2.0; and reports labelled values that leak, notes the guard
  would hold back, grocery words lost and exact matches with the reference text. Model findings are warnings.

Explicit classifiers keep the default set (which includes `AGE` and `DATE_OF_BIRTH`) from touching sizes and
quantities like "5 oz" or "register 4".

## Why it matters
Free-text notes are where customer details hide in otherwise clean order data. Version 2.0 is a dedicated detection
model with fixed classifiers instead of free-text labels, typed placeholders a downstream reader can still follow
("call [NAME] at [PHONE_NUMBER]"), and a per-row `error_message` so a failed row is visible instead of silently
passed through. The guard is the safety net: a note with a residual email or phone number is held back.

## How to run
```bash
python features/databricks/day-62-order-notes-ai-mask/mask_notes.py          # reference masks + guard, writes result.json
python features/databricks/day-62-order-notes-ai-mask/mask_notes.py --sql    # the SQL
pytest -q tests/test_day62_databricks_ai_mask.py                              # no credentials
bash features/databricks/day-62-order-notes-ai-mask/cloud.sh                  # GitHub Actions (DATABRICKS_HOST / TOKEN)
```
Needs: a workspace admin to turn on **ai_mask version 2.0** on the Previews page, and a region with AI Functions
batch inference.

## Cost
One read-only statement on the serverless SQL warehouse, 12 short notes: a few cents of serverless compute and AI
Functions inference at most; on Free Edition, inside the daily quota. Nothing is created.

## Result (local reference)
| # | Note (synthetic) | Expected after ai_mask 2.0 |
|---|---|---|
| 1 | Leave at side door. Call Maria Lopez at 312-555-0147 if the oat milk is out. | Leave at side door. Call [NAME] at [PHONE_NUMBER] if the oat milk is out. |
| 2 | Deliver to 1420 W Fulton St, unit 3B. Bananas must be green. | Deliver to [STREET_ADDRESS], unit 3B. Bananas must be green. |
| 3 | Email the receipt to j.okafor@example.com. Any brand of brown eggs is fine. | Email the receipt to [EMAIL_ADDRESS]. Any brand of brown eggs is fine. |
| 4 | Ask for Priya Nair or Dev Raman at the front desk. Keep the ice cream in the freezer bag. | Ask for [NAME_1] or [NAME_2] at the front desk. Keep the ice cream in the freezer bag. |
| 5 | No substitutions on baby formula. Text 773-555-0198 when outside. | No substitutions on baby formula. Text [PHONE_NUMBER] when outside. |
| 6 | Gift order for Tom Becker at 88 Lake Shore Dr. Add a card saying happy birthday. | Gift order for [NAME] at [STREET_ADDRESS]. Add a card saying happy birthday. |
| 7 | Pickup only. Sourdough loaf sliced thin, cheddar block not shredded. | Pickup only. Sourdough loaf sliced thin, cheddar block not shredded. |
| 8 | If nobody answers, email ana.silva@example.com or call 312-555-0110 before leaving the eggs. | If nobody answers, email [EMAIL_ADDRESS] or call [PHONE_NUMBER] before leaving the eggs. |
| 9 | Two bags of gala apples. Contact Wei Zhang, wei.zhang@example.org, 630-555-0175. | Two bags of gala apples. Contact [NAME], [EMAIL_ADDRESS], [PHONE_NUMBER]. |
| 10 | Ring the bell at 2210 N Clark St. Baby spinach 5 oz, two packs. | Ring the bell at [STREET_ADDRESS]. Baby spinach 5 oz, two packs. |
| 11 | Luis Ortega prefers paper bags. Call 312-555-0123 or 312-555-0124. | [NAME] prefers paper bags. Call [PHONE_NUMBER_1] or [PHONE_NUMBER_2]. |
| 12 | Store note: price check whole milk 1 gal at register 4. | Store note: price check whole milk 1 gal at register 4. |

Cloud: not run yet (the workspace still refuses compute, see the daily report); the workflow records a warning until it can.
