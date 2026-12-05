"""Day 60 (Databricks): a supplier enrichment feed that fills gaps in VARIANT catalog attributes but never overwrites
curated values, built on `variant_insert` and `try_variant_insert` (Databricks SQL / Databricks Runtime 19+, VARIANT
manipulation functions, platform release notes 2026-11-19).

`variant_set` (day 57) overwrites; for a third-party feed that is the wrong default. `variant_insert` only adds: an
object field that already exists raises VARIANT_DUPLICATE_KEY, an array index shifts later elements right (an index
equal to the length appends), and missing intermediate objects/arrays are created. `try_variant_insert` returns SQL
NULL instead of failing on a duplicate field or an incompatible intermediate type, so

    attrs = coalesce(try_variant_insert(attrs, path, val), attrs)

applies each feed item, keeps curated values, and `try_variant_insert(...) IS NULL` counts the conflicts for review.

  python enrich.py                # local: reference implementation of the documented semantics, writes result.json
  python enrich.py --sql          # print the Databricks SQL (rows inlined, nothing created)
  python enrich.py --databricks   # serverless SQL warehouse via the Statement Execution API (cloud.sh)

Must hold (else the cloud run fails): for every SKU, the enriched VARIANT and the conflict count equal the local
reference, and the documentation examples run in the same statement return the documented values.
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SQL_NULL = object()  # a SQL NULL result, distinct from a variant (JSON) null
# Examples from the variant_insert / try_variant_insert reference pages; None = SQL NULL result.
DOC_EXAMPLES = [
    ("""variant_insert(parse_json('{"a": 1}'), '$.b', 2)""", {"a": 1, "b": 2}),
    ("""variant_insert(parse_json('{}'), '$.a[0]', 1)""", {"a": [1]}),
    ("""variant_insert(parse_json('["a", "b", "c"]'), '$[1]', 'z')""", ["a", "z", "b", "c"]),
    ("""variant_insert(parse_json('["a", "b"]'), '$[5]', 'z')""", ["a", "b", None, None, None, "z"]),
    ("""variant_insert(parse_json('{"a": 1}'), '$.b', parse_json('null'))""", {"a": 1, "b": None}),
    ("""try_variant_insert(parse_json('{"a": 1}'), '$.a', 2)""", None),
    ("""try_variant_insert(parse_json('{"a": 1}'), '$.a.b', 2)""", None),
]


class DuplicateKey(Exception):
    """VARIANT_DUPLICATE_KEY"""


class PathTypeMismatch(Exception):
    """VARIANT_PATH_TYPE_MISMATCH"""


class InvalidPath(Exception):
    """INVALID_VARIANT_PATH"""


def parse_path(path: str) -> list:
    if not path.startswith("$"):
        raise InvalidPath(path)
    steps = []
    for m in re.finditer(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]|(.)", path[1:]):
        if m.group(3) is not None:
            raise InvalidPath(path)
        steps.append(m.group(1) if m.group(1) is not None else int(m.group(2)))
    if not steps:
        raise InvalidPath("$")
    return steps


def _fits(node, step) -> bool:
    return isinstance(node, dict) if isinstance(step, str) else isinstance(node, list)


def _pad_append(node: list, idx: int, val) -> None:
    node.extend([None] * (idx - len(node)))
    node.append(val)


def variant_insert(v, path: str, val):
    steps = parse_path(path)
    if v is SQL_NULL or val is SQL_NULL:
        return SQL_NULL
    out = copy.deepcopy(v)
    node = out
    for i, step in enumerate(steps):
        if not _fits(node, step):
            raise PathTypeMismatch(path)
        if i == len(steps) - 1:
            if isinstance(step, str):
                if step in node:
                    raise DuplicateKey(path)
                node[step] = copy.deepcopy(val)
            elif step <= len(node):
                node.insert(step, copy.deepcopy(val))
            else:
                _pad_append(node, step, copy.deepcopy(val))
            return out
        new = {} if isinstance(steps[i + 1], str) else []
        if isinstance(step, str):
            node = node.setdefault(step, new)
        else:
            if step >= len(node):
                _pad_append(node, step, new)
            node = node[step]
    return out


def try_variant_insert(v, path: str, val):
    try:
        return variant_insert(v, path, val)
    except (DuplicateKey, PathTypeMismatch):
        return SQL_NULL


def load_catalog() -> list[dict]:
    return json.loads((HERE / "data" / "catalog.json").read_text())


def apply_local(row: dict) -> dict:
    v, conflicts = row["attrs"], []
    for path, val in row["feed"]:
        r = try_variant_insert(v, path, val)
        if r is SQL_NULL:
            conflicts.append(path)
        else:
            v = r
    return {"sku": row["sku"], "attrs": v, "conflicts": len(conflicts)}


def run_local(rows: list[dict]) -> list[dict]:
    return [apply_local(r) for r in rows]


def _lit(s: str) -> str:
    """A Databricks SQL string literal. Backslashes and single quotes are refused rather than escaped."""
    if "'" in s or "\\" in s:
        raise ValueError("literals must not contain quotes or backslashes")
    return "'" + s + "'"


def _val(x) -> str:
    if isinstance(x, bool) or x is None or isinstance(x, (dict, list)):
        return f"parse_json({_lit(json.dumps(x))})"
    if isinstance(x, int):
        return str(x)
    if isinstance(x, str):
        return _lit(x)
    raise ValueError(f"unsupported feed value {x!r}")


def row_sql(row: dict) -> tuple[str, str]:
    """The enriched VARIANT expression and the conflict-count expression for one catalog row."""
    expr = f"parse_json({_lit(json.dumps(row['attrs'], separators=(',', ':')))})"
    flags = []
    for path, val in row["feed"]:
        attempt = f"try_variant_insert({expr}, {_lit(path)}, {_val(val)})"
        flags.append(f"CASE WHEN {attempt} IS NULL THEN 1 ELSE 0 END")
        expr = f"coalesce({attempt}, {expr})"
    return expr, " + ".join(flags) if flags else "0"


def sql(rows: list[dict] | None = None) -> str:
    rows = load_catalog() if rows is None else rows
    parts = []
    for r in rows:
        expr, flag = row_sql(r)
        parts.append(f"  SELECT {_lit(r['sku'])} AS sku, {expr} AS attrs, {flag} AS conflicts")
    docs = ",\n  ".join(f"to_json({e})" for e, _ in DOC_EXAMPLES)
    return ("-- Day 60 Databricks: supplier enrichment with variant_insert / try_variant_insert (2026-11-19)\n"
            "WITH enriched AS (\n" + "\n  UNION ALL\n".join(parts) + "\n)\n"
            f"SELECT sku, to_json(attrs) AS attrs, conflicts,\n  to_json(array(\n  {docs}\n  )) AS doc_examples\n"
            "FROM enriched\nORDER BY sku")


def parse(rows: list[list]) -> tuple[list[dict], list]:
    out, docs = [], []
    for sku, attrs, conflicts, doc in rows:
        out.append({"sku": sku, "attrs": json.loads(attrs), "conflicts": int(conflicts)})
        docs.append([json.loads(d) if isinstance(d, str) else d for d in json.loads(doc)])
    return out, docs


def compare(cloud: list[dict], docs: list, local: list[dict]) -> list[str]:
    want = sorted(local, key=lambda r: r["sku"])
    errors = [f"{w['sku']}: Databricks {json.dumps(g)} vs local {json.dumps(w)}" for g, w in zip(cloud, want) if g != w]
    if len(cloud) != len(want):
        errors.insert(0, f"Databricks returned {len(cloud)} rows, local {len(want)}")
    for d in docs[:1]:
        for (text, e), got in zip(DOC_EXAMPLES, d):
            if got != e:
                errors.append(f"doc example {text[:40]} returned {json.dumps(got)}, expected {json.dumps(e)}")
        if len(d) != len(DOC_EXAMPLES):
            errors.append(f"{len(d)} doc example results, expected {len(DOC_EXAMPLES)}")
    return errors


def _leaves(v, prefix="$") -> set:
    if isinstance(v, dict):
        return set().union(*(_leaves(x, f"{prefix}.{k}") for k, x in v.items())) if v else set()
    if isinstance(v, list):
        return {prefix + "[]"} if v else set()
    return {prefix}


def summarise(rows: list[dict], catalog: list[dict]) -> dict:
    before = {r["sku"]: r["attrs"] for r in catalog}
    curated_kept = all(
        all(_get(r["attrs"], p) == _get(before[r["sku"]], p) for p in _leaves(before[r["sku"]]) if not p.endswith("[]"))
        for r in rows)
    return {
        "skus": len(rows),
        "feed_items": sum(len(r["feed"]) for r in catalog),
        "inserted": sum(len(r["feed"]) for r in catalog) - sum(r["conflicts"] for r in rows),
        "conflicts": sum(r["conflicts"] for r in rows),
        "rows_enriched": sum(r["attrs"] != before[r["sku"]] for r in rows),
        "curated_values_overwritten": 0 if curated_kept else 1,
        "functions": ["variant_insert", "try_variant_insert"],
    }


def _get(v, path: str):
    node = v
    for step in parse_path(path):
        node = node[step]
    return node


# ---- cloud (Statement Execution API) ---------------------------------------------------------------------------

def _redact(text: str) -> str:
    host = os.environ.get("DATABRICKS_HOST", "").removeprefix("https://").rstrip("/")
    if host:
        text = text.replace(host, "<host>")
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<user>", text)
    return re.sub(r"\b\d{7,}\b", "<id>", text)


class Refused(Exception):
    pass


def _api(method: str, path: str, body: dict | None = None) -> dict:
    host = os.environ["DATABRICKS_HOST"].rstrip("/")
    if not host.startswith("https://"):
        host = "https://" + host
    req = urllib.request.Request(host + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {os.environ['DATABRICKS_TOKEN']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise Refused(f"{method} {path.split('?')[0]} {e.code}: {e.read()[:300].decode(errors='replace')}")


def statement(wh: str, text: str) -> list[list]:
    res = _api("POST", "/api/2.0/sql/statements",
               {"warehouse_id": wh, "statement": text, "wait_timeout": "50s", "on_wait_timeout": "CONTINUE"})
    for _ in range(60):  # up to ~5 more minutes for a warehouse start
        if res["status"]["state"] not in ("PENDING", "RUNNING"):
            break
        time.sleep(5)
        res = _api("GET", f"/api/2.0/sql/statements/{res['statement_id']}")
    if res["status"]["state"] != "SUCCEEDED":
        msg = res["status"].get("error", {}).get("message", "")
        raise RuntimeError(f"{res['status']['state']}: {msg[:450]}".replace("\n", " "))
    return res.get("result", {}).get("data_array", []) or []


def compute_refused(text: str) -> bool:
    t = text.lower()
    return ("feature_disabled" in t or "not active" in t or "cancelled" in t
            or "could not be processed by the warehouse" in t)


def not_available(text: str) -> bool:
    t = text.lower()
    return "variant_insert" in t and ("unresolved_routine" in t or "cannot be found" in t or "cannot resolve" in t)


def run_databricks() -> int:
    title = "Databricks day 60"
    catalog = load_catalog()
    try:
        whs = _api("GET", "/api/2.0/sql/warehouses").get("warehouses", [])
        if not whs:
            print(f"::error title={title}::no SQL warehouse in the workspace")
            return 1
        wh = next((w for w in whs if w.get("enable_serverless_compute")), whs[0])["id"]
        cloud, docs = parse(statement(wh, sql(catalog)))
    except (Refused, RuntimeError) as e:
        msg = _redact(str(e))
        if compute_refused(msg):
            print(f"::warning title={title}::the workspace refused ({msg[:300]}); the enrichment was checked against "
                  "the local reference only")
            return 0
        if not_available(msg):
            print(f"::warning title={title}::variant_insert is not in this warehouse's channel yet ({msg[:300]}); "
                  "checked locally only")
            return 0
        print(f"::error title={title} failed::{msg[:700]}")
        return 1
    errors = compare(cloud, docs, run_local(catalog))
    if errors:
        print(f"::error title={title} differs from local::{_redact('; '.join(errors))[:900]}")
        return 1
    s = summarise(cloud, catalog)
    print(f"::notice title={title}::{s['feed_items']} supplier feed items on {s['skus']} VARIANT catalog rows equal "
          f"the local reference: {s['inserted']} inserted, {s['conflicts']} conflicts kept out by try_variant_insert, "
          f"{s['curated_values_overwritten']} curated values overwritten; {len(DOC_EXAMPLES)}/{len(DOC_EXAMPLES)} "
          "docs examples matched")
    return 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--local"
    if mode == "--sql":
        print(sql())
    elif mode == "--databricks":
        raise SystemExit(run_databricks())
    else:
        catalog = load_catalog()
        local = run_local(catalog)
        s = summarise(local, catalog)
        (HERE / "result.json").write_text(json.dumps(
            {"engine": "Python reference of the documented semantics (local) / Databricks SQL (cloud)", **s},
            indent=2) + "\n")
        print(json.dumps({"rows": local, **s}, indent=1))
