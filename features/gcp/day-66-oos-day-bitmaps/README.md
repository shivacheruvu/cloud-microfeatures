# Day 66 · Google Cloud · Out-of-stock day bitmaps rolled up with BIT_OR / BIT_AND / BIT_XOR on BYTES

**New platform feature:** **`BYTES` arguments in the `BIT_AND`, `BIT_OR` and `BIT_XOR` aggregate functions** (GA):
the bitwise aggregates, which used to take only `INT64`, now also take `BYTES` values of equal length and return
`BYTES`. Announced under BigQuery in the [Google Cloud release notes](https://docs.cloud.google.com/release-notes) on
**2026-12-09** (released today; see also the
[BigQuery release notes](https://docs.cloud.google.com/bigquery/docs/release-notes) and the
[aggregate functions reference](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/aggregate_functions#bit_or),
which documents "BYTES (requires input BYTES to have the same length)").

## What it does
Every night each store sends one **4-byte bitmap per product** for the 28-day window 2026-11-09 .. 2026-12-06:
bit *d* (most significant bit of byte 0 = day 0) is 1 if the product was out of stock that day. 4 stores x 8
products, synthetic with a fixed seed ([`oos_bitmaps.py`](oos_bitmaps.py)), with two things planted:

- a supplier outage: large eggs out at **every** store 2026-11-26 .. 11-28 (Thanksgiving week);
- a resend: den-02 recounted and sent version 2 for milk, cranberries and pumpkin puree.

One query ([`chain_rollup.sql`](chain_rollup.sql), bitmaps inlined as `FROM_HEX(...)`) answers three questions with
one aggregate each:

| Aggregate | Over | Answer |
|---|---|---|
| `BIT_OR(oos)` | latest bitmap of each store, per product | days **at least one** store was out |
| `BIT_AND(oos)` | latest bitmap of each store, per product | days **every** store was out: a supplier problem, not a store one |
| `BIT_XOR(oos)` | version 1 and 2 of a resent bitmap | exactly the **days the recount changed** |

The local run computes the same answers twice: DuckDB's `bit_or` / `bit_and` / `bit_xor` on `BIT` strings, and plain
Python set algebra. `cloud.sh` runs the query in BigQuery and requires every hex result to equal the local answer. A
second query ([`length_guard.sql`](length_guard.sql)) feeds `BIT_OR` a 3-byte and a 4-byte bitmap; the docs say the
lengths must match, so it should be refused (reported as a notice; a warning if BigQuery pads instead). DuckDB refuses
the same input ("Cannot OR bit strings of different sizes").

## Why it matters
A day-per-bit bitmap keeps 28 days of availability in 4 bytes per store and product, and a whole year in 46. Before
this change, a chain rollup meant either an `INT64` (64 days at most) or unpacking every bit into rows and grouping
again. With `BYTES` the window can be as long as needed and the rollup stays one aggregate: OR for coverage, AND for
chain-wide outages, XOR for change detection between two uploads.

## How to run
```bash
python features/gcp/day-66-oos-day-bitmaps/oos_bitmaps.py      # local DuckDB + Python run, writes result.json
pytest -q tests/test_day66_gcp_bit_aggregates_bytes.py
GCP_PROJECT_ID=... bash features/gcp/day-66-oos-day-bitmaps/cloud.sh   # in GitHub Actions (keyless)
```

## Cost
Two queries over inlined literals: 0 bytes scanned, so $0 under on-demand pricing (`--maximum_bytes_billed` 20 MiB
cap). Nothing is created, so nothing needs cleaning up.

## Result (local: DuckDB 2.0 and plain Python agree)
| Product | Days a store was out (`BIT_OR`) | Days every store was out (`BIT_AND`) |
|---|---|---|
| Large eggs 12 ct | 12 / 28 | **2026-11-26, 11-27, 11-28** |
| Whole milk 1 gal | 12 / 28 | none |
| All-purpose flour 5 lb | 11 / 28 | none |
| Fresh cranberries 12 oz | 8 / 28 | none |
| Pumpkin puree 15 oz | 8 / 28 | none |
| Bananas per lb | 6 / 28 | none |
| Sparkling water 12 pk | 5 / 28 | none |
| Unsalted butter 1 lb | 2 / 28 | none |

`BIT_XOR` of den-02's two uploads: milk changed on 11-11 and 11-30, cranberries on 11-11 and 11-12, pumpkin puree on
11-10 and 12-04 (6 days, 2 per product, exactly the flipped ones).

**Cloud (2026-12-09):** the first run after #202 merged confirmed the length guard ("BIT_OR with BYTES does not allow
inputs of different lengths") but the main query failed: `Column 4 in UNION ALL has incompatible types: STRING,
INT64`. BigQuery types an uncast `NULL` as `INT64` in a set operation (DuckDB doesn't), so the resend branch's empty
hex columns are now `CAST(NULL AS STRING)` and a test guards against bare nulls. Fixed forward in #203.

**Cloud, second run (after #203 merged): ran and matched.** All 8 product rollups (`BIT_OR`, `BIT_AND`) and 3 resend
diffs (`BIT_XOR`) from BigQuery equal the local DuckDB and Python answers: the chain-wide egg outage 11-26 to 11-28,
and the 6 changed resend days. The length guard refused again: "BIT_OR with BYTES does not allow inputs of different
lengths".
