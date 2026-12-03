"""Day 59 (Google Cloud): match long supplier recall bulletins to the catalog product they recall with
**embeddinggemma-2** in BigQuery's `AI.EMBED` (Preview, BigQuery release notes, 2026-11-23: "supports an 8,192-token
context window and is designed for embedding long text").

Six supplier quality bulletins share the same ~3,200-word template (timing, shelf removal, counting, customer notices,
disposal, and the standard 90-site distribution list). Only the last section, "Affected product", says which product
is recalled and why, and it starts beyond token 2,048. Six catalog products are embedded with the same model and each
bulletin is matched to its nearest product by cosine similarity. Because every bulletin shares the same template, a
product that resembles the template itself can win every row, so the match also uses *centred* scores (each product's
score minus its mean over the six bulletins). `embeddinggemma-300m` (day 53; max sequence length 2,048 tokens) is run
on the same bulletins for comparison: if it only reads the first 2,048 tokens, all six bulletins look the same to it.

  python recall_match.py                     # local: builds the bulletins, word-overlap baselines, writes result.json
  python recall_match.py --sql MODEL         # print the BigQuery SQL for MODEL (bulletins inlined, nothing created)
  python recall_match.py --check MODEL OUT   # read bq's JSON output for MODEL, print annotations (cloud.sh)

Must hold for embeddinggemma-2 (else the run fails): 36 (bulletin, product) scores, no error status, one embedding
size, every score in [-1, 1], no two bulletins with the same embedding (cosine < 0.999: the model read past the shared
template) and at least 4 of 6 bulletins matched (raw or centred). Fewer than 6 is a warning. embeddinggemma-300m is
warning-only.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODELS = ("embeddinggemma-2", "embeddinggemma-300m")
REGIONS = ("North", "South", "East", "West", "Central", "Lakes")
N_SITES = 90
GEMMA_300M_MAX_TOKENS = 2048
GEMMA_2_MAX_TOKENS = 8192
STOP = set("a an and are as at be by for from in is it of on or so the this to was with per not should only one "
           "some may that which have has been used sold".split())


def load() -> dict:
    return json.loads((HERE / "data" / "notices.json").read_text())


def template() -> str:
    body = (HERE / "data" / "bulletin_template.txt").read_text().strip()
    sites = "\n".join(
        f"Store {101 + i}, {REGIONS[i % len(REGIONS)]} region: remove the affected batches from sale, quarantine them, "
        f"count them by batch and confirm the actions in the quality portal within four hours."
        for i in range(N_SITES))
    return body + "\n\n" + sites + "\n\nSection 10. "


def bulletin(n: dict) -> str:
    return template() + n["tail"]


def est_tokens(text: str) -> tuple[int, int]:
    """(low, high) token estimates without the Gemma tokenizer: about 4 characters per token for English prose, and
    every digit counted as its own token on top of the words for the high side."""
    words = len(text.split())
    digits = sum(c.isdigit() for c in text)
    return len(text) // 5, int(words * 1.35) + digits


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if w not in STOP and len(w) > 2}


def overlap(a: str, b: str) -> float:
    wa, wb = words(a), words(b)
    return len(wa & wb) / len(wb) if wb else 0.0


def top1(scores: dict[str, dict[str, float]]) -> dict[str, str | None]:
    """Best product per bulletin; a tie for first place is no match."""
    out = {}
    for nid, row in scores.items():
        best = max(row.values())
        winners = [s for s, v in row.items() if abs(v - best) < 1e-12]
        out[nid] = winners[0] if len(winners) == 1 else None
    return out


def centred(scores: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    skus = next(iter(scores.values())).keys()
    mean = {s: sum(r[s] for r in scores.values()) / len(scores) for s in skus}
    return {n: {s: v - mean[s] for s, v in r.items()} for n, r in scores.items()}


def correct(matches: dict[str, str | None], truth: dict[str, str]) -> int:
    return sum(matches[n] == truth[n] for n in truth)


def run_local(data: dict) -> dict:
    tmpl = template()
    truth = {n["notice_id"]: n["sku"] for n in data["notices"]}
    full = {n["notice_id"]: bulletin(n) for n in data["notices"]}
    # What a 2,048-token reader sees: the first ~2,048 tokens (at most 4 characters each) are all template.
    cut = GEMMA_300M_MAX_TOKENS * 4
    head = {nid: t[:cut] for nid, t in full.items()}
    names = {p["sku"]: p["name"] for p in data["products"]}
    sc_full = {nid: {s: overlap(t, nm) for s, nm in names.items()} for nid, t in full.items()}
    sc_head = {nid: {s: overlap(t, nm) for s, nm in names.items()} for nid, t in head.items()}
    lo, hi = est_tokens(tmpl)
    totals = [est_tokens(t) for t in full.values()]
    return {
        "engine": "word overlap (local baseline) / AI.EMBED with embeddinggemma-2 and embeddinggemma-300m + "
                  "COSINE_DISTANCE (cloud)",
        "bulletins": len(full),
        "products": len(names),
        "template_words": len(tmpl.split()),
        "template_tokens_est": [lo, hi],
        "bulletin_tokens_est_max": max(h for _, h in totals),
        "affected_section_starts_after_char": len(tmpl),
        "heads_identical_at_2048_tokens": len(set(head.values())) == 1,
        "word_overlap_full_top1": correct(top1(sc_full), truth),
        "word_overlap_first_2048_tokens_top1": correct(top1(sc_head), truth),
    }


def _q(s: str) -> str:
    if "'''" in s or "\\" in s:
        raise ValueError("bulletin text must not contain triple quotes or backslashes")
    return "'''" + s + "'''"


def sql(data: dict, model: str) -> str:
    if model not in MODELS:
        raise ValueError(f"unknown model {model}")
    notices = ",\n    ".join(f"STRUCT({_q(n['notice_id'])} AS notice_id, {_q(n['tail'])} AS tail)"
                             for n in data["notices"])
    products = ",\n    ".join(f"STRUCT({_q(p['sku'])} AS sku, {_q(p['name'])} AS name)" for p in data["products"])
    return f"""-- Day 59 Google Cloud: long recall bulletins matched to products with AI.EMBED, model {model}
WITH notices AS (
  SELECT n.notice_id, CONCAT({_q(template())}, n.tail) AS text
  FROM UNNEST([
    {notices}
  ]) AS n
),
products AS (
  SELECT * FROM UNNEST([
    {products}
  ])
),
ne AS (
  SELECT notice_id, LENGTH(text) AS chars, AI.EMBED(text, model => '{model}') AS e FROM notices
),
pe AS (
  SELECT sku, AI.EMBED(name, model => '{model}') AS e FROM products
),
ok_ne AS (SELECT * FROM ne WHERE ARRAY_LENGTH(e.result) > 0),
nn AS (
  SELECT a.notice_id, MAX(1 - COSINE_DISTANCE(a.e.result, b.e.result)) AS max_sim_other_notice
  FROM ok_ne AS a JOIN ok_ne AS b ON a.notice_id != b.notice_id
  GROUP BY a.notice_id
)
SELECT
  ne.notice_id, pe.sku, ne.chars,
  IFNULL(ARRAY_LENGTH(ne.e.result), 0) AS notice_dims,
  IFNULL(ARRAY_LENGTH(pe.e.result), 0) AS product_dims,
  IFNULL(ne.e.status, '') AS notice_status,
  IFNULL(pe.e.status, '') AS product_status,
  IF(ARRAY_LENGTH(ne.e.result) > 0 AND ARRAY_LENGTH(pe.e.result) > 0,
     1 - COSINE_DISTANCE(ne.e.result, pe.e.result), NULL) AS sim,
  nn.max_sim_other_notice
FROM ne CROSS JOIN pe
LEFT JOIN nn USING (notice_id)
ORDER BY notice_id, sku
"""


def _redact(s: str) -> str:
    return re.sub(r"[0-9]{6,}", "<number>", s.replace("\n", " "))[:300]


def check(data: dict, model: str, rows: list[dict]) -> tuple[list[str], list[str], dict]:
    """Returns (errors, warnings, summary) for bq's JSON rows. Errors fail the run for embeddinggemma-2."""
    truth = {n["notice_id"]: n["sku"] for n in data["notices"]}
    skus = [p["sku"] for p in data["products"]]
    errors, warnings = [], []
    if len(rows) != len(truth) * len(skus):
        errors.append(f"expected {len(truth) * len(skus)} rows, got {len(rows)}")
    statuses = sorted({r.get(k) or "" for r in rows for k in ("notice_status", "product_status")} - {""})
    if statuses:
        errors.append("AI.EMBED status: " + _redact(statuses[0]))
    dims = sorted({int(r.get(k) or 0) for r in rows for k in ("notice_dims", "product_dims")})
    if dims != [d for d in dims if d > 0] or len(dims) != 1:
        errors.append(f"embedding sizes {dims}")
    scores: dict[str, dict[str, float]] = {n: {} for n in truth}
    max_other: dict[str, float] = {}
    for r in rows:
        if r.get("sim") is None or r["notice_id"] not in scores:
            continue
        v = float(r["sim"])
        if not -1.0000001 <= v <= 1.0000001:
            errors.append(f"score out of range for {r['notice_id']}/{r['sku']}: {v}")
        scores[r["notice_id"]][r["sku"]] = v
        if r.get("max_sim_other_notice") is not None:
            max_other[r["notice_id"]] = float(r["max_sim_other_notice"])
    complete = all(len(scores[n]) == len(skus) for n in truth)
    summary = {"model": model, "dims": dims[0] if len(dims) == 1 else None,
               "max_sim_between_bulletins": round(max(max_other.values()), 4) if max_other else None}
    if not complete:
        errors.append("missing scores")
        return errors, warnings, summary
    raw_m, cen_m = top1(scores), top1(centred(scores))
    summary.update({"top1_raw": correct(raw_m, truth), "top1_centred": correct(cen_m, truth),
                    "wrong_centred": {n: cen_m[n] for n in truth if cen_m[n] != truth[n]}})
    if summary["max_sim_between_bulletins"] is not None and summary["max_sim_between_bulletins"] >= 0.999:
        errors.append(f"two bulletins embed the same (cosine {summary['max_sim_between_bulletins']}): "
                      "the model did not read the affected-product section")
    best = max(summary["top1_raw"], summary["top1_centred"])
    if best < 4:
        errors.append(f"only {best} of 6 bulletins matched their product")
    elif best < 6:
        warnings.append(f"{best} of 6 bulletins matched their product")
    return errors, warnings, summary


def summarise_local(data: dict) -> dict:
    res = run_local(data)
    res["headline"] = (f"{res['bulletins']} recall bulletins of ~{res['template_tokens_est'][0]}-"
                       f"{res['template_tokens_est'][1]} tokens of shared template: the recalled product is named "
                       f"only past token 2,048")
    return res


def main(argv: list[str]) -> int:
    data = load()
    if argv[:1] == ["--sql"]:
        print(sql(data, argv[1]), end="")
        return 0
    if argv[:1] == ["--check"]:
        model, path = argv[1], argv[2]
        text = Path(path).read_text()
        start = 0 if text.startswith("[") else text.find("\n[") + 1   # skip bq's warning lines
        rows = json.loads(text[start:]) if start or text.startswith("[") else []
        errors, warnings, summary = check(data, model, rows)
        fail = errors if model == "embeddinggemma-2" else []
        for e in errors:
            level = "error" if fail else "warning"
            print(f"::{level} title=Day 59 {model}::{e}")
        for w in warnings:
            print(f"::warning title=Day 59 {model}::{w}")
        print(f"::notice title=Day 59 {model}::" + json.dumps(summary, separators=(",", ":")))
        return 1 if fail else 0
    res = summarise_local(data)
    (HERE / "result.json").write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
