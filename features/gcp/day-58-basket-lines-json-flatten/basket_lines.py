"""Day 58 (Google Cloud): one row per basket line from app orders whose line items arrive nested at any depth, with
BigQuery's **JSON_FLATTEN** (GA, BigQuery release notes, 2026-11-11).

Eight online orders come from three versions of the shopping app. Version 6 sends `lines` as a flat list; version 7
groups lines by bag (a list of lists), and splits bags into cold / ambient (lists of lists of lists); a bundle is one
object carrying its own `items` list; removed items are sent as `null`; a one-item order sends `lines` as a single
object; one cart is empty and one was abandoned before `lines` was written.

`JSON_FLATTEN(json)` returns an `ARRAY<JSON>` of every non-array value directly in the input or inside consecutively
nested arrays. Objects are kept whole (so the bundle stays one line), JSON nulls are kept (and filtered out here with
`JSON_TYPE`), a single object comes back as a one-element array, and SQL NULL stays NULL. The baseline is what a query
could do before: `JSON_QUERY_ARRAY(j, '$.lines')`, one level only.

  python basket_lines.py                # local: Python reference flatten, writes result.json
  python basket_lines.py --sql          # print the BigQuery SQL (orders inlined, nothing created)
  python basket_lines.py --compare OUT  # check bq's JSON output against the local run (cloud.sh)

Must hold (else the run fails): for every order, the SKUs in order, the line total in cents, the number of flattened
elements and the one-level baseline equal the local run; and the documentation example
`JSON_FLATTEN(JSON '[[[1, 2], 3], {"a": 4}, true]')` returns `[1, 2, 3, {"a": 4}, true]`.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOC_INPUT = '[[[1, 2], 3], {"a": 4}, true]'
DOC_OUTPUT = [1, 2, 3, {"a": 4}, True]


def load_orders() -> list[dict]:
    return json.loads((HERE / "data" / "orders.json").read_text())


def json_flatten(v):
    """Reference for JSON_FLATTEN on a parsed JSON value. None stands for SQL NULL (a missing `lines`)."""
    if v is None:
        return None
    if not isinstance(v, list):
        return [v]
    out = []
    for child in v:
        out.extend(json_flatten(child) if isinstance(child, list) else [child])
    return out


_MISSING = object()


def _lines(payload: dict):
    """JSON_QUERY(j, '$.lines'): SQL NULL (None) for a missing key. A JSON null value isn't used in the data."""
    v = payload.get("lines", _MISSING)
    if v is _MISSING or v is None:
        return None
    return v


def _one_level(v) -> list:
    """JSON_QUERY_ARRAY(j, '$.lines'): the array's elements, or nothing when `lines` isn't an array."""
    return v if isinstance(v, list) else []


def _cents(line: dict) -> int:
    return int(line["qty"]) * int(line["price_cents"])


def order_row(o: dict) -> dict:
    lines = _lines(o["payload"])
    flat = json_flatten(lines)
    objs = [e for e in (flat or []) if isinstance(e, dict)]
    base = [e for e in _one_level(lines) if isinstance(e, dict)]
    return {"order_id": o["order_id"], "flat_elements": len(flat or []), "skus": [e["sku"] for e in objs],
            "total_cents": sum(_cents(e) for e in objs), "one_level_lines": len(base),
            "one_level_cents": sum(_cents(e) for e in base)}


def run_local(orders: list[dict]) -> list[dict]:
    return [order_row(o) for o in orders]


def _q(s: str) -> str:
    if "'" in s or "\\" in s:
        raise ValueError("order payloads must not contain quotes or backslashes")
    return "'" + s + "'"


def sql(orders: list[dict]) -> str:
    rows = ",\n    ".join(
        f"STRUCT({_q(o['order_id'])} AS order_id, {_q(json.dumps(o['payload'], separators=(',', ':')))} AS payload)"
        for o in orders)
    return f"""-- Day 58 Google Cloud: basket lines at any nesting depth with JSON_FLATTEN (GA 2026-11-11)
WITH orders AS (
  SELECT order_id, PARSE_JSON(payload) AS j
  FROM UNNEST([
    {rows}
  ])
),
flat AS (
  SELECT order_id, j, JSON_FLATTEN(JSON_QUERY(j, '$.lines')) AS elems
  FROM orders
)
SELECT
  order_id,
  IFNULL(ARRAY_LENGTH(elems), 0) AS flat_elements,
  ARRAY(SELECT STRING(e.sku) FROM UNNEST(elems) AS e WITH OFFSET AS pos
        WHERE JSON_TYPE(e) = 'object' ORDER BY pos) AS skus,
  (SELECT IFNULL(SUM(INT64(e.qty) * INT64(e.price_cents)), 0) FROM UNNEST(elems) AS e
   WHERE JSON_TYPE(e) = 'object') AS total_cents,
  (SELECT COUNT(*) FROM UNNEST(JSON_QUERY_ARRAY(j, '$.lines')) AS e
   WHERE JSON_TYPE(e) = 'object') AS one_level_lines,
  (SELECT IFNULL(SUM(INT64(e.qty) * INT64(e.price_cents)), 0) FROM UNNEST(JSON_QUERY_ARRAY(j, '$.lines')) AS e
   WHERE JSON_TYPE(e) = 'object') AS one_level_cents,
  TO_JSON_STRING(JSON_FLATTEN(JSON '{DOC_INPUT}')) AS doc_example
FROM flat
ORDER BY order_id
"""


def parse_cloud(rows: list[dict]) -> tuple[list[dict], list]:
    out, docs = [], []
    for r in rows:
        skus = r.get("skus") or []
        if isinstance(skus, str):
            skus = json.loads(skus)
        out.append({"order_id": r["order_id"], "flat_elements": int(r["flat_elements"]), "skus": list(skus),
                    "total_cents": int(r["total_cents"]), "one_level_lines": int(r["one_level_lines"]),
                    "one_level_cents": int(r["one_level_cents"])})
        docs.append(json.loads(r["doc_example"]) if r.get("doc_example") else None)
    return out, docs


def compare(cloud: list[dict], docs: list, local: list[dict]) -> list[str]:
    errors = []
    if len(cloud) != len(local):
        errors.append(f"BigQuery returned {len(cloud)} rows, local {len(local)}")
    for g, w in zip(cloud, local):
        if g != w:
            errors.append(f"{w['order_id']}: BigQuery {json.dumps(g)} vs local {json.dumps(w)}")
    bad_doc = [d for d in docs if d != DOC_OUTPUT]
    if bad_doc:
        errors.append(f"doc example returned {json.dumps(bad_doc[0])}, expected {json.dumps(DOC_OUTPUT)}")
    return errors


def summarise(rows: list[dict]) -> dict:
    lines = sum(len(r["skus"]) for r in rows)
    base = sum(r["one_level_lines"] for r in rows)
    return {
        "orders": len(rows),
        "basket_lines_json_flatten": lines,
        "basket_lines_one_level": base,
        "lines_missed_one_level": lines - base,
        "basket_total_usd": round(sum(r["total_cents"] for r in rows) / 100, 2),
        "one_level_total_usd": round(sum(r["one_level_cents"] for r in rows) / 100, 2),
        "json_nulls_dropped": sum(r["flat_elements"] - len(r["skus"]) for r in rows),
        "orders_fully_seen_one_level": sum(r["one_level_lines"] == len(r["skus"]) for r in rows),
    }


if __name__ == "__main__":
    orders = load_orders()
    local = run_local(orders)
    if len(sys.argv) > 1 and sys.argv[1] == "--sql":
        print(sql(orders), end="")
    elif len(sys.argv) > 2 and sys.argv[1] == "--compare":
        raw = Path(sys.argv[2]).read_text()
        start = raw.find("[")  # bq may print a warning line before the JSON
        try:
            cloud, docs = parse_cloud(json.loads(raw[start:]) if start >= 0 else [])
        except (ValueError, KeyError, TypeError) as e:
            print(f"::error title=Day 58 unreadable BigQuery output::{e!r} {raw[max(start, 0):max(start, 0) + 300]}")
            raise SystemExit(1)
        errors = compare(cloud, docs, local)
        if errors:
            print(f"::error title=Day 58 JSON_FLATTEN differs from local::{'; '.join(errors)[:900]}")
            raise SystemExit(1)
        s = summarise(cloud)
        print(f"::notice title=Google Cloud day 58 JSON_FLATTEN::{s['orders']} app orders -> "
              f"{s['basket_lines_json_flatten']} basket lines (${s['basket_total_usd']}), equal to the local run; "
              f"one-level JSON_QUERY_ARRAY saw {s['basket_lines_one_level']} lines (${s['one_level_total_usd']}) and "
              f"read {s['orders_fully_seen_one_level']}/{s['orders']} orders completely. {s['json_nulls_dropped']} "
              f"JSON nulls kept by JSON_FLATTEN were dropped with JSON_TYPE; the docs example matched.")
    else:
        s = summarise(local)
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "Python reference flatten (local) / BigQuery JSON_FLATTEN (cloud)", **s}, indent=2) + "\n")
        print(json.dumps({"per_order": local, **s}, indent=1))
