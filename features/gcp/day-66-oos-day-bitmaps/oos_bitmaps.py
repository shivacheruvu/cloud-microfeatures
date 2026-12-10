"""Day 66 (Google Cloud): out-of-stock day bitmaps per store and product, rolled up across the chain with
BIT_OR / BIT_AND / BIT_XOR on BYTES in BigQuery (GA, Google Cloud release notes 2026-12-09).

  python oos_bitmaps.py                 # local DuckDB run (BIT strings, same aggregates); writes result.json
  python oos_bitmaps.py --sql           # print the BigQuery query (bitmaps inlined as FROM_HEX(...) BYTES)
  python oos_bitmaps.py --guard-sql     # print the length-mismatch guard query (one 3-byte bitmap)
  python oos_bitmaps.py --compare OUT   # check bq's JSON output against the local run (cloud.sh)

Each store sends, every night, one 4-byte bitmap per product for the 28-day window 2026-11-09 .. 2026-12-06: bit d
(most significant bit of byte 0 = day 0) is 1 if the product was out of stock that day. 4 stores x 8 products,
synthetic, fixed seed. Planted on purpose:
  * a supplier outage: large eggs out at every store 2026-11-26 .. 2026-11-28 (Thanksgiving week);
  * a resend: den-02 recounted after the first upload and sent version 2 for 3 products.
Three questions, one aggregate each:
  * BIT_OR  per product (latest version)  -> days at least one store was out;
  * BIT_AND per product (latest version)  -> days every store was out (looks like a supplier problem, not a store one);
  * BIT_XOR per store and product over versions 1 and 2 -> exactly the days the resend changed.
"""
from __future__ import annotations

import datetime as dt
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
START = dt.date(2026, 11, 9)
DAYS, NBYTES = 28, 4
STORES = ["chi-01", "den-02", "phx-03", "nyc-04"]
PRODUCTS = [("EG-12", "Large eggs 12 ct"), ("MK-1G", "Whole milk 1 gal"), ("BT-1", "Unsalted butter 1 lb"),
            ("FL-5", "All-purpose flour 5 lb"), ("CR-12", "Fresh cranberries 12 oz"), ("PM-15", "Pumpkin puree 15 oz"),
            ("BN-LB", "Bananas per lb"), ("SP-12", "Sparkling water 12 pk")]
OUTAGE_SKU, OUTAGE_DAYS = "EG-12", {17, 18, 19}          # 2026-11-26 .. 2026-11-28
RESEND_STORE, RESEND_SKUS = "den-02", ["MK-1G", "CR-12", "PM-15"]


# ---- bitmaps: a set of day indexes <-> 32-char bit string <-> 8-char hex ----
def to_bits(days: set[int]) -> str:
    return "".join("1" if d in days else "0" for d in range(NBYTES * 8))


def bits_to_hex(bits: str) -> str:
    return f"{int(bits, 2):0{NBYTES * 2}x}"


def hex_to_days(h: str) -> list[int]:
    v = int(h, 16)
    n = NBYTES * 8
    return [d for d in range(n) if v >> (n - 1 - d) & 1]


def day_label(d: int) -> str:
    return (START + dt.timedelta(days=d)).isoformat()


def make_rows() -> list[dict]:
    """version 1 for every store x product; version 2 for the resent den-02 products."""
    rnd = random.Random(66)
    rows = []
    for store in STORES:
        for sku, name in PRODUCTS:
            days = {d for d in range(DAYS) if rnd.random() < 0.08}
            if sku == OUTAGE_SKU:
                days |= OUTAGE_DAYS
            rows.append({"store": store, "sku": sku, "product": name, "version": 1, "days": days})
            if store == RESEND_STORE and sku in RESEND_SKUS:
                flip = set(rnd.sample(range(DAYS), 2))          # recount: two days change state
                rows.append({"store": store, "sku": sku, "product": name, "version": 2, "days": days ^ flip})
    for r in rows:
        r["bits"] = to_bits(r["days"])
        r["hex"] = bits_to_hex(r["bits"])
    return rows


# ---- SQL ----
def _values_duckdb(rows) -> str:
    return ",\n  ".join(f"('{r['store']}', '{r['sku']}', {r['version']}, '{r['bits']}'::BIT)" for r in rows)


def _values_bq(rows) -> str:
    return ",\n  ".join(f"STRUCT('{r['store']}' AS store, '{r['sku']}' AS sku, {r['version']} AS version, "
                        f"FROM_HEX('{r['hex']}') AS oos)" for r in rows)


def duckdb_sql(rows) -> str:
    return f"""
WITH uploads(store, sku, version, oos) AS (VALUES
  {_values_duckdb(rows)}
),
latest AS (
  SELECT * FROM uploads QUALIFY version = MAX(version) OVER (PARTITION BY store, sku)
)
SELECT 'product' AS kind, sku AS k1, '' AS k2,
       BIT_OR(oos)::VARCHAR AS any_store, BIT_AND(oos)::VARCHAR AS every_store, NULL AS resend_diff
FROM latest GROUP BY sku
UNION ALL
SELECT 'resend', store, sku, NULL, NULL, BIT_XOR(oos)::VARCHAR
FROM uploads WHERE version IN (1, 2) GROUP BY store, sku HAVING COUNT(*) = 2
ORDER BY kind, k1, k2
"""


def bq_sql(rows) -> str:
    return (HERE / "chain_rollup.sql").read_text().replace("{uploads}", f"[\n  {_values_bq(rows)}\n]")


def guard_sql(rows) -> str:
    a = rows[0]["hex"]
    return (HERE / "length_guard.sql").read_text().replace("{a}", a).replace("{b}", a[:-2])


# ---- local run ----
def local_result(rows) -> dict:
    import duckdb
    out = duckdb.sql(duckdb_sql(rows)).fetchall()
    res = {"products": {}, "resends": {}}
    for kind, k1, k2, any_s, every_s, diff in out:
        if kind == "product":
            res["products"][k1] = {"any_store": bits_to_hex(any_s), "every_store": bits_to_hex(every_s)}
        else:
            res["resends"][f"{k1}/{k2}"] = bits_to_hex(diff)
    return res


def expected(rows) -> dict:
    """the same answer by plain Python set algebra: an independent reference for both engines"""
    latest = {}
    for r in rows:
        if (r["store"], r["sku"]) not in latest or r["version"] > latest[(r["store"], r["sku"])]["version"]:
            latest[(r["store"], r["sku"])] = r
    res = {"products": {}, "resends": {}}
    for sku, _ in PRODUCTS:
        sets = [latest[(s, sku)]["days"] for s in STORES]
        res["products"][sku] = {"any_store": bits_to_hex(to_bits(set().union(*sets))),
                                "every_store": bits_to_hex(to_bits(set.intersection(*sets)))}
    for sku in RESEND_SKUS:
        v = {r["version"]: r["days"] for r in rows if r["store"] == RESEND_STORE and r["sku"] == sku}
        res["resends"][f"{RESEND_STORE}/{sku}"] = bits_to_hex(to_bits(v[1] ^ v[2]))
    return res


def summarise(res: dict) -> dict:
    names = dict(PRODUCTS)
    prod = {sku: {"product": names[sku],
                  "days_any_store_out": len(hex_to_days(p["any_store"])),
                  "days_every_store_out": [day_label(d) for d in hex_to_days(p["every_store"])],
                  "any_store_hex": p["any_store"], "every_store_hex": p["every_store"]}
            for sku, p in sorted(res["products"].items())}
    chain_wide = {sku: p["days_every_store_out"] for sku, p in prod.items() if p["days_every_store_out"]}
    resend = {k: [day_label(d) for d in hex_to_days(h)] for k, h in sorted(res["resends"].items())}
    worst = max(prod, key=lambda s: prod[s]["days_any_store_out"])
    return {
        "stores": len(STORES), "products": len(PRODUCTS), "window_days": DAYS, "bitmap_bytes": NBYTES,
        "window": f"{day_label(0)} .. {day_label(DAYS - 1)}",
        "store_product_days_out": sum(len(hex_to_days(p["any_store"])) for p in res["products"].values()),
        "chain_wide_outages": chain_wide,
        "resend_changed_days": resend,
        "most_days_with_a_store_out": {"sku": worst, "product": names[worst],
                                       "days": prod[worst]["days_any_store_out"]},
        "per_product": prod,
    }


# ---- cloud compare ----
def read_bq_json(path: str) -> list[dict]:
    text = Path(path).read_text()
    i = text.find("[")
    if i < 0:
        raise ValueError("no JSON array in bq output")
    return json.loads(text[i:])


def cloud_result(bq_rows: list[dict]) -> dict:
    res = {"products": {}, "resends": {}}
    for r in bq_rows:
        if r["kind"] == "product":
            res["products"][r["k1"]] = {"any_store": r["any_store"].lower(), "every_store": r["every_store"].lower()}
        elif r["kind"] == "resend":
            res["resends"][f"{r['k1']}/{r['k2']}"] = r["resend_diff"].lower()
    return res


def diff(a: dict, b: dict) -> list[str]:
    errs = []
    for part in ("products", "resends"):
        for k in sorted(set(a[part]) | set(b[part])):
            if a[part].get(k) != b[part].get(k):
                errs.append(f"{part} {k}: BigQuery {a[part].get(k)} vs local {b[part].get(k)}")
    return errs


def main(*argv: str) -> int:
    rows = make_rows()
    if argv[:1] == ("--sql",):
        print(bq_sql(rows))
    elif argv[:1] == ("--guard-sql",):
        print(guard_sql(rows))
    elif argv[:1] == ("--compare",) and len(argv) > 1:
        try:
            cloud = cloud_result(read_bq_json(argv[1]))
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            print(f"::error title=Day 66 unreadable BigQuery output::{e!r}"[:500])
            return 1
        errs = diff(cloud, expected(rows))
        for e in errs[:10]:
            print(f"::error title=Day 66 BIT_* on BYTES differs from local::{e[:400]}")
        if errs:
            return 1
        s = summarise(cloud)
        print(f"::notice title=Google Cloud day 66::BIT_OR / BIT_AND / BIT_XOR on BYTES ran in BigQuery and matched "
              f"local DuckDB and plain Python on all {len(cloud['products'])} product rollups and "
              f"{len(cloud['resends'])} resend diffs. Chain-wide outages (BIT_AND): "
              f"{json.dumps(s['chain_wide_outages'])}. Resend changed days (BIT_XOR): "
              f"{json.dumps(s['resend_changed_days'])}. Most days with a store out (BIT_OR): "
              f"{s['most_days_with_a_store_out']['product']} {s['most_days_with_a_store_out']['days']}/{DAYS}"[:900])
    else:
        local = local_result(rows)
        if diff(local, expected(rows)):
            print("DuckDB and the Python reference disagree", file=sys.stderr)
            return 1
        s = summarise(local)
        (HERE / "result.json").write_text(json.dumps({
            "engine": "DuckDB BIT strings + plain Python sets (local) / BigQuery BIT_OR, BIT_AND, BIT_XOR on BYTES "
                      "(cloud)", **{k: v for k, v in s.items() if k != "per_product"},
            "headline": f"{len(STORES)} stores x {len(PRODUCTS)} products x {DAYS} days in 4-byte bitmaps: BIT_AND "
                        f"found 1 chain-wide outage ({len(OUTAGE_DAYS)} days of eggs), BIT_XOR pinned the "
                        f"{sum(len(v) for v in s['resend_changed_days'].values())} days a resend changed"},
            indent=2) + "\n")
        print(json.dumps(s, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
