# Day 73 · Databricks · One restock job, three triggers

**New platform feature:** **Multiple triggers for Lakeflow Jobs** (GA): a job takes a `triggers` array in `JobSettings`
with up to five triggers of any mix of types (schedule, periodic, file arrival, table update, model, job completion),
each with its own `pause_status` and its own `overrides.job_parameters`. Any active trigger starts a run. Announced in
the [Databricks release notes, December 2026](https://docs.databricks.com/aws/en/release-notes/product/2026/december)
on **2026-12-07**. Reference: [Automate jobs with schedules and triggers](https://docs.databricks.com/aws/en/jobs/triggers).

## Why it matters
The restock planner had one schedule: 05:30 every morning. A legacy job can't also have a file arrival trigger, so a
supplier manifest that landed at 09:40 waited until the next morning for a plan, or someone ran it by hand. Now the
**same job** (same task, same permissions, same run history) keeps its morning plan and adds two more triggers. Each
trigger tells the task why it ran through the `source` job parameter.

| Trigger | Config | `source` |
|---|---|---|
| file arrival | `/Volumes/<catalog>/cmf_day73/supplier_drops/`, wait 120 s after the last file, at least 300 s between runs | `supplier_drop` |
| schedule | `0 30 5 * * ?`, `America/Chicago` | `morning_plan` |
| periodic | every 4 hours | `intraday_topup` |

## Result: one store day (local simulation)
Six supplier manifests land in the volume: three DC truck files at 04:10-04:13, a bakery file at 09:40 and two dairy
files at 15:05-15:06.

| | Runs | Longest wait from manifest to plan |
|---|---|---|
| one schedule (before) | 1 (05:30) | **1,190 min** (09:40 → 05:30 next day) |
| three triggers (now) | 10: 3 `supplier_drop` (04:15, 09:42, 15:08), 1 `morning_plan`, 6 `intraday_topup` | **5 min** |

The file arrival trigger batches the three truck files into one run (it waits for 2 quiet minutes).

## The API rules (local model and cloud check)
[`restock_triggers.py`](restock_triggers.py) runs one scenario, locally against an in-memory model of the documented
rules and in the cloud against the Jobs 2.2 REST API:

| Step | Expected |
|---|---|
| create the planner with 3 triggers, **all `PAUSED`** | accepted; read back: 3 triggers, every sent field kept (paused, `source` overrides) |
| update with 2 triggers (drop the periodic one) | accepted; the **whole array is replaced**: 2 triggers |
| 6 triggers | refused (400): at most 5 |
| `triggers` next to a legacy `schedule` | refused (400) |
| continuous next to periodic | refused (400): continuous can't be combined |
| delete the job | deleted (with the scratch schema, volume and workspace folder) |

## Run it
```bash
python features/databricks/day-73-restock-multi-triggers/restock_triggers.py   # local, writes result.json
python -m pytest tests/test_day73_databricks_multi_triggers.py                 # no credentials
bash features/databricks/day-73-restock-multi-triggers/cloud.sh               # DATABRICKS_HOST / DATABRICKS_TOKEN
```

**Cloud:** [`cloud.sh`](cloud.sh) needs **no compute**: every trigger is paused, so the job never runs. It uses the
Unity Catalog (schema, volume), Workspace (task script) and Jobs REST APIs and deletes everything it creates. If the
workspace refuses the `triggers` array (a workspace admin enables **Multiple Triggers** on the Previews page where it
isn't on yet) or the token's scopes, the run warns and the day stays verified locally.

## Cost
$0: REST metadata calls only (about 15), no warehouse, cluster or job run. Works on Databricks Free Edition.
