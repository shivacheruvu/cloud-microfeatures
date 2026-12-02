"""Day 57 (Databricks): nightly product-attribute patches applied inside a VARIANT column with the new VARIANT
manipulation functions (Databricks SQL / Databricks Runtime 19+, platform release notes, 2026-11-19):
`variant_set`, `variant_delete`, `variant_array_append`, `variant_pick` and `try_variant_set`.

Six catalog rows keep their attributes as one VARIANT (name, price object, allergens array, tags array, promo,
supplier). The nightly feed sends small patches: a price rise that keeps the old price for the shelf tag and drops
an expired promo, a recipe change that appends an allergen, a supplier contact that must leave the catalog, a
malformed patch, a tag removal that shifts the array, and a field whose parent object doesn't exist yet. Before these
functions, each patch meant parsing to a STRUCT or JSON string and rebuilding the whole value.

After patching, `variant_pick(attrs, '$.name', '$.price.cents', '$.allergens')` cuts the slim shelf-label payload,
keeping the parent structure.

  python patches.py                # local: reference implementation of the documented semantics, writes result.json
  python patches.py --sql          # print the Databricks SQL (rows inlined, nothing created)
  python patches.py --databricks   # serverless SQL warehouse via the Statement Execution API (cloud.sh)

Must hold (else the cloud run fails): for every SKU, the patched VARIANT, the shelf label and the rejected-patch flag
equal the local reference, and the five documentation examples checked in the same statement return the documented
values.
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
LABEL_PATHS = ("$.name", "$.price.cents", "$.allergens")
# Examples from the function reference pages, run in the cloud statement next to the catalog.
DOC_EXAMPLES = [
    ("""variant_set(parse_json('{"a": 1}'), '$.a', 2)""", {"a": 2}),
    ("""variant_set(parse_json('["a", "b", "c"]'), '$[3]', 'z')""", ["a", "b", "c", "z"]),
    ("""variant_delete(parse_json('[1, 2, 3]'), '$[0]', '$[0]')""", [3]),
    ("""variant_array_append(parse_json('[1]'), '$', parse_json('[2, 3]'))""", [1, [2, 3]]),
    ("""variant_pick(parse_json('{"a": {"b": 1, "c": 2}, "d": 3}'), '$.a.b')""", {"a": {"b": 1}}),
]


class PathTypeMismatch(Exception):
    """VARIANT_PATH_TYPE_MISMATCH"""


class InvalidPath(Exception):
    """INVALID_VARIANT_PATH"""


def parse_path(path: str) -> list:
    if not path.startswith("$"):
        raise InvalidPath(path)
    steps, rest = [], path[1:]
    for m in re.finditer(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]|(.)", rest):
        if m.group(3) is not None:
            raise InvalidPath(path)
        steps.append(m.group(1) if m.group(1) is not None else int(m.group(2)))
    return steps


def _fits(node, step) -> bool:
    return isinstance(node, dict) if isinstance(step, str) else isinstance(node, list)


def _exists(node, step) -> bool:
    return step in node if isinstance(step, str) else step < len(node)


def _new_container(step):
    return {} if isinstance(step, str) else []


def _put(node, step, val):
    if isinstance(step, str):
        node[step] = val
    elif step < len(node):
        node[step] = val
    else:
        node.extend([None] * (step - len(node)))
        node.append(val)


def variant_set(v, path: str, val, create_if_missing: bool = True):
    steps = parse_path(path)
    if not steps:
        raise InvalidPath("$")
    out = copy.deepcopy(v)
    node = out
    for i, step in enumerate(steps):
        if not _fits(node, step):
            raise PathTypeMismatch(path)
        last = i == len(steps) - 1
        if last:
            if _exists(node, step) or create_if_missing:
                _put(node, step, copy.deepcopy(val))
            return out
        if not _exists(node, step):
            if not create_if_missing:
                return v
            _put(node, step, _new_container(steps[i + 1]))
        node = node[step]
    return out


def try_variant_set(v, path: str, val, create_if_missing: bool = True):
    try:
        return variant_set(v, path, val, create_if_missing)
    except PathTypeMismatch:
        return None


def variant_delete(v, *paths: str):
    out = copy.deepcopy(v)
    for path in paths:
        steps = parse_path(path)
        if not steps:
            raise InvalidPath("$")
        node = out
        for step in steps[:-1]:
            if not (_fits(node, step) and _exists(node, step)):
                node = None
                break
            node = node[step]
        last = steps[-1]
        if node is not None and _fits(node, last) and _exists(node, last):
            del node[last]
    return out


def variant_array_append(v, path: str, val):
    out = copy.deepcopy(v)
    node = out
    for step in parse_path(path):
        if not _fits(node, step):
            raise PathTypeMismatch(path)
        if not _exists(node, step):
            return v
        node = node[step]
    if not isinstance(node, list):
        raise PathTypeMismatch(path)
    node.append(copy.deepcopy(val))
    return out


def variant_pick(v, *paths: str):
    chosen = []
    for path in paths:
        steps, node, ok = parse_path(path), v, True
        for step in steps:
            if not (_fits(node, step) and _exists(node, step)):
                ok = False
                break
            node = node[step]
        if ok:
            chosen.append(tuple(steps))
    if not isinstance(v, (dict, list)):
        return v

    def build(node, prefix: tuple):
        if prefix in chosen:
            return copy.deepcopy(node)
        under = [c for c in chosen if c[:len(prefix)] == prefix and len(c) > len(prefix)]
        if isinstance(node, dict):
            return {k: build(node[k], prefix + (k,)) for k in node if any(c[len(prefix)] == k for c in under)}
        return [build(node[i], prefix + (i,)) for i in range(len(node)) if any(c[len(prefix)] == i for c in under)]

    return build(v, ())


def load_catalog() -> list[dict]:
    return json.loads((HERE / "data" / "catalog.json").read_text())


def apply_local(row: dict) -> dict:
    v, rejected = row["attrs"], False
    for op, *args in row["ops"]:
        if op == "set":
            v = variant_set(v, *args)
        elif op == "try_set":
            r = try_variant_set(v, *args)
            rejected = rejected or r is None
            v = v if r is None else r
        elif op == "delete":
            v = variant_delete(v, *args)
        elif op == "append":
            v = variant_array_append(v, *args)
        else:
            raise ValueError(op)
    return {"sku": row["sku"], "attrs": v, "label": variant_pick(v, *LABEL_PATHS), "rejected": rejected}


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
    raise ValueError(f"unsupported patch value {x!r}")


def row_sql(row: dict) -> tuple[str, str]:
    """The patched VARIANT expression and the rejected-patch flag expression for one catalog row."""
    expr, flags = f"parse_json({_lit(json.dumps(row['attrs'], separators=(',', ':')))})", []
    for op, *args in row["ops"]:
        if op == "set":
            expr = f"variant_set({expr}, {_lit(args[0])}, {_val(args[1])})"
        elif op == "try_set":
            attempt = f"try_variant_set({expr}, {_lit(args[0])}, {_val(args[1])})"
            flags.append(f"{attempt} IS NULL")
            expr = f"coalesce({attempt}, {expr})"
        elif op == "delete":
            expr = f"variant_delete({expr}, {', '.join(_lit(p) for p in args)})"
        elif op == "append":
            expr = f"variant_array_append({expr}, {_lit(args[0])}, {_val(args[1])})"
        else:
            raise ValueError(op)
    return expr, (" OR ".join(flags) if flags else "false")


def sql(rows: list[dict] | None = None) -> str:
    rows = load_catalog() if rows is None else rows
    parts = []
    for r in rows:
        expr, flag = row_sql(r)
        parts.append(f"  SELECT {_lit(r['sku'])} AS sku, {expr} AS attrs, {flag} AS rejected")
    picks = ", ".join(_lit(p) for p in LABEL_PATHS)
    docs = ",\n  ".join(f"to_json({e})" for e, _ in DOC_EXAMPLES)
    return (f"-- Day 57 Databricks: catalog patches with VARIANT manipulation functions (2026-11-19)\n"
            f"WITH patched AS (\n" + "\n  UNION ALL\n".join(parts) + "\n)\n"
            f"SELECT sku, to_json(attrs) AS attrs, to_json(variant_pick(attrs, {picks})) AS label, rejected,\n"
            f"  to_json(array(\n  {docs}\n  )) AS doc_examples\n"
            f"FROM patched\nORDER BY sku")


def parse(rows: list[list]) -> tuple[list[dict], list]:
    out, docs = [], []
    for sku, attrs, label, rejected, doc in rows:
        out.append({"sku": sku, "attrs": json.loads(attrs), "label": json.loads(label),
                    "rejected": str(rejected).lower() == "true"})
        docs.append([json.loads(d) if isinstance(d, str) else d for d in json.loads(doc)])
    return out, docs


def compare(cloud: list[dict], docs: list, local: list[dict]) -> list[str]:
    want = sorted(local, key=lambda r: r["sku"])
    errors = [f"{w['sku']}: Databricks {json.dumps(g)} vs local {json.dumps(w)}" for g, w in zip(cloud, want) if g != w]
    if len(cloud) != len(want):
        errors.insert(0, f"Databricks returned {len(cloud)} rows, local {len(want)}")
    expected = [e for _, e in DOC_EXAMPLES]
    for d in docs[:1]:
        for (text, e), got in zip(DOC_EXAMPLES, d):
            if got != e:
                errors.append(f"doc example {text.split('(')[0]} returned {json.dumps(got)}, expected {json.dumps(e)}")
        if len(d) != len(expected):
            errors.append(f"{len(d)} doc example results, expected {len(expected)}")
    return errors


def summarise(rows: list[dict], catalog: list[dict]) -> dict:
    before = {r["sku"]: r["attrs"] for r in catalog}
    return {
        "skus": len(rows),
        "patches": sum(len(r["ops"]) for r in catalog),
        "rows_changed": sum(r["attrs"] != before[r["sku"]] for r in rows),
        "patches_rejected": sum(r["rejected"] for r in rows),
        "supplier_contacts_left": sum("contact" in r["attrs"].get("supplier", {}) for r in rows),
        "label_bytes": sum(len(json.dumps(r["label"], separators=(",", ":"))) for r in rows),
        "full_bytes": sum(len(json.dumps(r["attrs"], separators=(",", ":"))) for r in rows),
        "functions": ["variant_set", "try_variant_set", "variant_delete", "variant_array_append", "variant_pick"],
    }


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
    return "variant_" in t and ("unresolved_routine" in t or "cannot be found" in t or "cannot resolve" in t)


def run_databricks() -> int:
    title = "Databricks day 57"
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
            print(f"::warning title={title}::the workspace refused ({msg[:300]}); the patches were checked against "
                  "the local reference only")
            return 0
        if not_available(msg):
            print(f"::warning title={title}::the VARIANT manipulation functions are not in this warehouse's channel "
                  f"yet ({msg[:300]}); checked locally only")
            return 0
        print(f"::error title={title} failed::{msg[:700]}")
        return 1
    errors = compare(cloud, docs, run_local(catalog))
    if errors:
        print(f"::error title={title} differs from local::{_redact('; '.join(errors))[:900]}")
        return 1
    s = summarise(cloud, catalog)
    print(f"::notice title={title}::{s['patches']} patches on {s['skus']} VARIANT catalog rows equal the local "
          f"reference: {s['rows_changed']} rows changed, {s['patches_rejected']} malformed patch kept out by "
          f"try_variant_set, {s['supplier_contacts_left']} supplier contacts left; variant_pick shelf labels "
          f"{s['label_bytes']} of {s['full_bytes']} bytes; 5/5 docs examples matched")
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
