# Day 55 · Databricks · Triage order messages with a native AI Function task

**New platform feature:** **AI Function tasks in Lakeflow Jobs and Declarative Automation Bundles** (Beta,
**2026-11-13**): a job task type, `ai_function_task`, that runs Document Parsing, AI Extract or Classification over a
volume or a Delta table and writes the result to Unity Catalog, managing its own execution (no cluster, warehouse or
serverless environment on the task). From the
[Databricks platform release notes](https://docs.databricks.com/aws/en/release-notes/product/2026/november)
(November 13, 2026, read on an earlier day; the page timed out on a permission prompt today). Field names follow
Databricks' [jobs skill, `ai-function-tasks.md`](https://github.com/databricks/databricks-agent-skills/blob/main/skills/databricks-jobs/references/ai-function-tasks.md)
(added 2026-11-21). Days 48 and 49 called AI functions (`ai_forecast`, `ai_decide`) from SQL; this is the first day using the job
task.

## What it does
24 messages from online-grocery customers ("the bag had no eggs in it", "the milk expired two days before it was
delivered", "they swapped my gluten-free bread for regular bread", ...) go into a Delta table with
`message_id` as the merge key. A one-task job classifies each into one of 7 issues support must fix:
missing_item, damaged_item, spoiled_or_expired, unwanted_substitute, late_or_no_delivery, billing_problem, praise.

```yaml
tasks:
  - task_key: classify_messages
    ai_function_task:
      delta_table:
        table_name: <catalog>.cmf_day55_order_issues.order_messages
        input_column: message
        merge_key_columns: [message_id]
      output: {catalog: <catalog>, schema: cmf_day55_order_issues, table: message_labels}
      ai_classify:
        version: "2.1"
        instructions: Classify an online grocery customer's message by the one issue support must fix.
        inline_labels:
          labels:
            - {name: missing_item, description: An item that was ordered and charged for did not arrive ...}
            - ...                                   # 7 labels, each with a description
```

The output table holds `response` and `error` (both VARIANT); the label is `response:response[0].value::STRING`.
`python triage.py --job` prints the full spec. A local check (`check_spec`) enforces the skill's rules: one source
and one function, no compute settings, 1-3 merge keys, `ai_classify` version 2.1, 2-10 unique labels.

## Why it matters
Support teams usually run classification as a notebook or SQL task on a cluster or warehouse they have to size.
The native task is declared in a bundle, runs incrementally on the merge key (only new or changed messages on the next
run), and leaves a governed table behind: no compute to manage.

## How to run
```bash
python features/databricks/day-55-order-issue-ai-task/triage.py --local   # keyword baseline; writes result.json
python features/databricks/day-55-order-issue-ai-task/triage.py --job     # print the job spec
pytest -q tests/test_day55_databricks_ai_function_task.py
```
`cloud.sh` (GitHub Actions) seeds a scratch schema, creates and runs the job through the Jobs 2.2 API, reads the
output table with the Statement Execution API, then deletes the job and the schema. AI output isn't deterministic,
so the check is: all 24 messages labelled with one of the 7 labels, no request or function errors, and at least
**85%** agreement with the answer key. An inactive workspace or a workspace without the task type is a warning.

## Cost
Databricks Free Edition: no bill. On a paid workspace, 24 short classification calls plus a few warehouse statements:
a few cents. Everything created is deleted.

## Result
| Method | Agreement with the answer key (24 messages) |
|---|---|
| Keyword lookup, first match (local) | **79%** (19/24) |
| Native `ai_function_task`, `ai_classify` 2.1 (cloud) | pending: the Free Edition workspace refuses compute |

The keyword lookup's 5 misses are the messages written to trip it: "no eggs ... I paid for a dozen" and "bananas ...
on the receipt" read as billing, "expired two days before it was delivered" as a late delivery, a crushed box with
"I'd like a refund" as billing, and "nothing was missing ... best order yet" as a missing item. Full numbers in
[`result.json`](result.json).
