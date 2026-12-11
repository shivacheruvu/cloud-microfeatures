"""Day 67 (Google Cloud): pseudonymize 10-digit loyalty card numbers with format-preserving encryption in BigQuery
(FPE_ENCRYPT / FPE_DECRYPT, FF1, GA, BigQuery release notes 2026-12-09), then do the cross-channel analysis on the
tokens only.

  python loyalty_fpe.py                     # local run: DuckDB plaintext answer + Python FF1 token answer; result.json
  python loyalty_fpe.py --keysets           # print the candidate KEYS.NEW_KEYSET expressions, one per line
  python loyalty_fpe.py --probe-sql I       # one-row FPE_ENCRYPT probe with candidate keyset I (cloud.sh)
  python loyalty_fpe.py --guard-sql I       # the same keyset made for 5 digits: POW(10, 5) < 1,000,000, must fail
  python loyalty_fpe.py --sql I             # the BigQuery script (data inlined) with candidate keyset I
  python loyalty_fpe.py --compare OUT       # check bq's JSON output against the local answer (cloud.sh)

Two sales channels key on the loyalty card number: in-store POS receipts and online orders. The analytics team should
never see a real card number, but still has to (a) count members per channel, (b) join the channels to find
cross-channel shoppers and their spend, and (c) keep a 10-digit card column so downstream schemas, validators and
dashboards don't change. FPE (FF1, NIST SP 800-38G) maps each 10-digit number to another 10-digit number,
deterministically for one keyset and tweak, so (a)-(c) work on the tokens, and a privileged view can decrypt.

Synthetic data, fixed seed: 36 members, 160 POS receipts, 60 online orders, plus 1 online order from a legacy 9-digit
card that FPE must refuse (SAFE.FPE_ENCRYPT returns NULL instead of failing the query). The cloud keyset is a fresh raw
test keyset (KEYS.NEW_KEYSET) on every run, so tokens differ run to run; every number the query reports does not
depend on the key, so it must equal the local answer exactly.
"""
from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TWEAK, OTHER_TWEAK = b"loyalty-card", b"partner-feed"
LEGACY_CARD = "770012345"   # 9 digits: an old card format FPE (input_length 10) must refuse

# The FPE reference page could not be read from the first run, only the concepts page ("a wrapped FPE_FF1 keyset
# (radix = 10, input_length = 6)"; the radix/length check is "raised at keyset creation"). The first cloud run
# (2026-12-10) refused five guesses and BigQuery named the signature: KEYS.NEW_KEYSET(STRING, metadata => STRING).
# cloud.sh tries these metadata formats in order with a one-row probe and uses the first that BigQuery accepts; each
# refusal's message is reported. The last one (no metadata) is only there for its error message.
KEYSETS = [
    "KEYS.NEW_KEYSET('FPE_FF1', metadata => '{{\"radix\": {r}, \"input_length\": {n}}}')",
    "KEYS.NEW_KEYSET('FPE_FF1', metadata => '{{\"radix\": \"{r}\", \"input_length\": \"{n}\"}}')",
    "KEYS.NEW_KEYSET('FPE_FF1', metadata => 'radix={r},input_length={n}')",
    "KEYS.NEW_KEYSET('FPE_FF1', metadata => 'radix: {r}, input_length: {n}')",
    "KEYS.NEW_KEYSET('FPE_FF1')",
]


# ---------------- FF1 (NIST SP 800-38G), used for the local token run ----------------
def _aes_ecb(key: bytes):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes   # only needed locally
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return lambda block: enc.update(block)


def _num(digits, radix: int) -> int:
    x = 0
    for d in digits:
        x = x * radix + d
    return x


def _str(x: int, radix: int, m: int) -> list[int]:
    out = [0] * m
    for i in range(m - 1, -1, -1):
        x, out[i] = divmod(x, radix)
    return out


def _ff1(key: bytes, tweak: bytes, digits: list[int], radix: int, decrypt: bool) -> list[int]:
    n, t = len(digits), len(tweak)
    if not (2 <= radix <= 65536) or n < 2 or radix ** n < 1_000_000 or any(not 0 <= d < radix for d in digits):
        raise ValueError("FF1: radix / length / digit out of range")
    aes = _aes_ecb(key)
    u, v = n // 2, n - n // 2
    a, b = list(digits[:u]), list(digits[u:])
    blen = math.ceil(math.ceil(v * math.log2(radix)) / 8)
    d = 4 * math.ceil(blen / 4) + 4
    p = bytes([1, 2, 1]) + radix.to_bytes(3, "big") + bytes([10, u % 256]) + n.to_bytes(4, "big") + t.to_bytes(4, "big")

    def round_y(i: int, half: list[int]) -> int:
        q = tweak + bytes((-t - blen - 1) % 16) + bytes([i]) + _num(half, radix).to_bytes(blen, "big")
        y = bytes(16)
        for k in range(0, len(p + q), 16):
            y = aes(bytes(x ^ z for x, z in zip(y, (p + q)[k:k + 16])))
        s = y
        j = 1
        while len(s) < d:
            s += aes(bytes(x ^ z for x, z in zip(y, j.to_bytes(16, "big"))))
            j += 1
        return int.from_bytes(s[:d], "big")

    rounds = range(9, -1, -1) if decrypt else range(10)
    for i in rounds:
        m = u if i % 2 == 0 else v
        if not decrypt:
            c = (_num(a, radix) + round_y(i, b)) % radix ** m
            a, b = b, _str(c, radix, m)
        else:
            c = (_num(b, radix) - round_y(i, a)) % radix ** m
            a, b = _str(c, radix, m), a
    return a + b


def ff1_encrypt(key: bytes, tweak: bytes, digits: list[int], radix: int = 10) -> list[int]:
    return _ff1(key, tweak, digits, radix, False)


def ff1_decrypt(key: bytes, tweak: bytes, digits: list[int], radix: int = 10) -> list[int]:
    return _ff1(key, tweak, digits, radix, True)


def fpe_token(key: bytes, card: str, tweak: bytes = TWEAK) -> str | None:
    """SAFE.FPE_ENCRYPT semantics for a 10-digit keyset: NULL (None) for anything that isn't exactly 10 digits."""
    if len(card) != 10 or not card.isdigit():
        return None
    return "".join(map(str, ff1_encrypt(key, tweak, [int(c) for c in card])))


# ---------------- data ----------------
def make_data(seed: int = 67) -> dict:
    rnd = random.Random(seed)
    cards = set()
    while len(cards) < 36:
        cards.add("".join(rnd.choice("0123456789") for _ in range(10)))
    cards = sorted(cards)
    cards[0] = "0" + cards[0][1:]          # a leading zero: the token must keep all 10 digits
    pos_members, online_members = cards[:30], cards[18:36]     # 12 members shop both channels
    pos = [(rnd.choice(pos_members), rnd.randint(350, 18500)) for _ in range(160)]
    online = [(rnd.choice(online_members), rnd.randint(2500, 26000)) for _ in range(60)]
    online.append((LEGACY_CARD, 4199))
    return {"pos": pos, "online": online}


# ---------------- answers ----------------
METRICS = ["pos_rows", "online_rows", "pos_cards", "online_cards", "cross_channel_cards", "cross_channel_spend_cents",
           "top_cross_channel_spend_cents", "rejected_rows", "bad_format_tokens", "unchanged_tokens",
           "roundtrip_failures", "distinct_token_gap", "tweak_collisions"]


def plaintext_answer(data: dict) -> dict:
    """The reference: DuckDB on the real card numbers (what the analysts may NOT see)."""
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE pos(card VARCHAR, cents BIGINT); CREATE TABLE online(card VARCHAR, cents BIGINT)")
    con.executemany("INSERT INTO pos VALUES (?, ?)", data["pos"])
    con.executemany("INSERT INTO online VALUES (?, ?)", data["online"])
    r = con.execute("""
        WITH p AS (SELECT card, SUM(cents) amt FROM pos GROUP BY card),
             o AS (SELECT card, SUM(cents) amt FROM online WHERE regexp_full_match(card, '[0-9]{10}') GROUP BY card),
             b AS (SELECT p.card, p.amt + o.amt AS total FROM p JOIN o USING (card))
        SELECT (SELECT COUNT(*) FROM pos), (SELECT COUNT(*) FROM online), (SELECT COUNT(*) FROM p),
               (SELECT COUNT(*) FROM o), (SELECT COUNT(*) FROM b), (SELECT SUM(total) FROM b),
               (SELECT MAX(total) FROM b),
               (SELECT COUNT(*) FROM online WHERE NOT regexp_full_match(card, '[0-9]{10}'))""").fetchone()
    vals = [int(x) for x in r] + [0, 0, 0, 0, 0]   # format, unchanged, round trip, distinct gap, tweak: all 0
    return dict(zip(METRICS, vals))


def python_answer(data: dict) -> dict:
    """The reference again in plain Python (no DuckDB): the cloud job has neither duckdb nor cryptography installed."""
    valid = lambda c: len(c) == 10 and c.isdigit()   # noqa: E731
    p, o = {}, {}
    for c, a in data["pos"]:
        p[c] = p.get(c, 0) + a
    for c, a in data["online"]:
        if valid(c):
            o[c] = o.get(c, 0) + a
    both = [p[c] + o[c] for c in p.keys() & o.keys()]
    vals = [len(data["pos"]), len(data["online"]), len(p), len(o), len(both), sum(both), max(both),
            sum(not valid(c) for c, _ in data["online"]), 0, 0, 0, 0, 0]
    return dict(zip(METRICS, vals))


def token_answer(data: dict, key: bytes) -> dict:
    """The same numbers computed only from FF1 tokens (what the analysts DO see), in plain Python."""
    pos = [(fpe_token(key, c), a, c) for c, a in data["pos"]]
    online = [(fpe_token(key, c), a, c) for c, a in data["online"]]
    p, o = {}, {}
    for tok, a, _ in pos:
        p[tok] = p.get(tok, 0) + a
    for tok, a, _ in online:
        if tok is not None:
            o[tok] = o.get(tok, 0) + a
    both = {t: p[t] + o[t] for t in p.keys() & o.keys()}
    toks = [t for t, _, _ in pos] + [t for t, _, _ in online if t is not None]
    plain_cards = {c for _, _, c in pos}
    return {
        "pos_rows": len(pos), "online_rows": len(online), "pos_cards": len(p), "online_cards": len(o),
        "cross_channel_cards": len(both), "cross_channel_spend_cents": sum(both.values()),
        "top_cross_channel_spend_cents": max(both.values()),
        "rejected_rows": sum(t is None for t, _, _ in online),
        "bad_format_tokens": sum(not (len(t) == 10 and t.isdigit()) for t in toks),
        "unchanged_tokens": sum(t == c for t, _, c in pos),
        "roundtrip_failures": sum("".join(map(str, ff1_decrypt(key, TWEAK, [int(x) for x in t]))) != c
                                  for t, _, c in pos),
        "distinct_token_gap": len({t for t, _, _ in pos}) - len(plain_cards),
        "tweak_collisions": sum(fpe_token(key, c, OTHER_TWEAK) == fpe_token(key, c) for c in plain_cards),
    }


# ---------------- BigQuery ----------------
def keyset_expr(i: int, radix: int = 10, n: int = 10) -> str:
    return KEYSETS[i].format(r=radix, n=n)


_FUNCS = """CREATE TEMP FUNCTION to_digits(s STRING) AS (
  ARRAY(SELECT CAST(c AS INT64) FROM UNNEST(SPLIT(s, '')) AS c WITH OFFSET o ORDER BY o));
CREATE TEMP FUNCTION from_digits(a ARRAY<INT64>) AS (
  IF(a IS NULL, CAST(NULL AS STRING),
     ARRAY_TO_STRING(ARRAY(SELECT CAST(d AS STRING) FROM UNNEST(a) AS d WITH OFFSET o ORDER BY o), '')));
"""


def probe_sql(i: int) -> str:
    return (f"DECLARE ks BYTES DEFAULT {keyset_expr(i)};\n{_FUNCS}"
            "SELECT from_digits(FPE_ENCRYPT(ks, to_digits('0123456789'), b'probe')) AS token;\n")


def guard_sql(i: int) -> str:
    return (f"DECLARE ks BYTES DEFAULT {keyset_expr(i, 10, 5)};\n{_FUNCS}"
            "SELECT from_digits(FPE_ENCRYPT(ks, to_digits('01234'), b'probe')) AS token;\n")


def _rows(rows) -> str:
    return ",\n    ".join(f"STRUCT('{c}' AS card, {a} AS cents)" for c, a in rows)


def bq_sql(i: int, data: dict | None = None) -> str:
    data = data or make_data()
    t, ot = TWEAK.decode(), OTHER_TWEAK.decode()
    return f"""DECLARE ks BYTES DEFAULT {keyset_expr(i)};
{_FUNCS}WITH pos AS (SELECT * FROM UNNEST([
    {_rows(data['pos'])}])),
online AS (SELECT * FROM UNNEST([
    {_rows(data['online'])}])),
-- staging: the only place real card numbers exist; SAFE. turns a wrong-length card into NULL instead of an error
pos_enc AS (SELECT card, from_digits(SAFE.FPE_ENCRYPT(ks, to_digits(card), b'{t}')) AS token, cents FROM pos),
online_enc AS (SELECT card, from_digits(SAFE.FPE_ENCRYPT(ks, to_digits(card), b'{t}')) AS token, cents FROM online),
-- analytics: tokens only
p AS (SELECT token, SUM(cents) AS amt FROM pos_enc GROUP BY token),
o AS (SELECT token, SUM(cents) AS amt FROM online_enc WHERE token IS NOT NULL GROUP BY token),
b AS (SELECT p.token, p.amt + o.amt AS total FROM p JOIN o USING (token)),
toks AS (SELECT token FROM pos_enc UNION ALL SELECT token FROM online_enc WHERE token IS NOT NULL),
pos_cards AS (SELECT DISTINCT card, token FROM pos_enc)
SELECT
  (SELECT COUNT(*) FROM pos) AS pos_rows,
  (SELECT COUNT(*) FROM online) AS online_rows,
  (SELECT COUNT(*) FROM p) AS pos_cards,
  (SELECT COUNT(*) FROM o) AS online_cards,
  (SELECT COUNT(*) FROM b) AS cross_channel_cards,
  (SELECT SUM(total) FROM b) AS cross_channel_spend_cents,
  (SELECT MAX(total) FROM b) AS top_cross_channel_spend_cents,
  (SELECT COUNTIF(token IS NULL) FROM online_enc) AS rejected_rows,
  (SELECT COUNTIF(NOT REGEXP_CONTAINS(token, r'^[0-9]{{10}}$')) FROM toks) AS bad_format_tokens,
  (SELECT COUNTIF(token = card) FROM pos_enc) AS unchanged_tokens,
  -- privileged path: decrypt with the same keyset and tweak
  (SELECT COUNTIF(from_digits(FPE_DECRYPT(ks, to_digits(token), b'{t}')) != card) FROM pos_enc) AS roundtrip_failures,
  (SELECT COUNT(DISTINCT token) - COUNT(DISTINCT card) FROM pos_enc) AS distinct_token_gap,
  -- a second domain (tweak) gives unrelated tokens, so a partner feed can't be joined to ours
  (SELECT COUNTIF(from_digits(FPE_ENCRYPT(ks, to_digits(card), b'{ot}')) = token) FROM pos_cards) AS tweak_collisions,
  (SELECT ANY_VALUE(token) FROM pos_enc WHERE STARTS_WITH(card, '0')) AS leading_zero_token;
"""


# ---------------- cloud compare ----------------
def read_bq_json(path: str) -> list[dict]:
    """bq --format=json output, possibly after a warning line; a script may print one list per statement: last one."""
    text, dec, found, i = Path(path).read_text(), json.JSONDecoder(), None, 0
    while (i := text.find("[", i)) != -1:
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        if isinstance(obj, list) and obj and all(isinstance(r, list) for r in obj):
            obj = next((r for r in reversed(obj) if r and all(isinstance(x, dict) for x in r)), None)
        if isinstance(obj, list) and obj and all(isinstance(r, dict) for r in obj):
            found = obj
        i = end
    if found is None:
        raise ValueError("no JSON rows in bq output")
    return found


def compare(row: dict, local: dict) -> list[str]:
    errs = []
    for k in METRICS:
        got = row.get(k)
        if got is None or int(got) != local[k]:
            errs.append(f"{k}: BigQuery {got} vs local {local[k]}")
    tok = row.get("leading_zero_token")
    if not (isinstance(tok, str) and len(tok) == 10 and tok.isdigit()):
        errs.append(f"leading-zero card's token is not 10 digits: {tok!r}")
    return errs


def main(*argv: str) -> int:
    data = make_data()
    if argv[:1] == ("--keysets",):
        print("\n".join(keyset_expr(i) for i in range(len(KEYSETS))))
    elif argv[:1] in (("--probe-sql",), ("--guard-sql",), ("--sql",)) and len(argv) > 1:
        i = int(argv[1])
        print({"--probe-sql": probe_sql, "--guard-sql": guard_sql, "--sql": bq_sql}[argv[0]](i))
    elif argv[:1] == ("--compare",) and len(argv) > 1:
        try:
            row = read_bq_json(argv[1])[-1]
        except (ValueError, OSError, IndexError) as e:
            print(f"::error title=Day 67 unreadable BigQuery output::{e!r}"[:500])
            return 1
        local = python_answer(data)
        errs = compare(row, local)
        for e in errs[:10]:
            print(f"::error title=Day 67 FPE result differs from local::{e[:400]}")
        if errs:
            return 1
        print(f"::notice title=Google Cloud day 67::FPE_ENCRYPT / FPE_DECRYPT ran in BigQuery and all {len(METRICS)} "
              f"numbers matched local: {local['pos_cards']} POS and {local['online_cards']} online members joined on "
              f"10-digit tokens -> {local['cross_channel_cards']} cross-channel shoppers, "
              f"${local['cross_channel_spend_cents'] / 100:,.2f} spend; {local['pos_rows']} tokens decrypted back, "
              f"0 kept their card number, the 9-digit legacy card was refused by SAFE.FPE_ENCRYPT, the partner tweak "
              f"gave 0 equal tokens")
    else:
        try:
            import duckdb  # noqa: F401
        except ImportError:
            print("duckdb is needed for the local run", file=sys.stderr)
            return 1
        local = plaintext_answer(data)
        key = bytes.fromhex("2B7E151628AED2A6ABF7158809CF4F3C")   # the NIST SP 800-38G sample key: public, test only
        tokens = token_answer(data, key)
        if tokens != local:
            print(f"token answer differs from plaintext answer: {tokens} vs {local}", file=sys.stderr)
            return 1
        sample = data["pos"][0][0]
        out = {
            "engine": "DuckDB on real card numbers + Python FF1 tokens (local) / BigQuery FPE_ENCRYPT, FPE_DECRYPT "
                      "(cloud)",
            **local,
            "example": {"card": sample, "token_with_nist_sample_key": fpe_token(key, sample)},
            "headline": f"{local['pos_cards']} POS + {local['online_cards']} online loyalty members joined on "
                        f"10-digit FPE tokens: {local['cross_channel_cards']} cross-channel shoppers spent "
                        f"${local['cross_channel_spend_cents'] / 100:,.2f}, same as on the real numbers; all "
                        f"{local['pos_rows']} tokens decrypt back, 1 legacy 9-digit card refused",
        }
        (HERE / "result.json").write_text(json.dumps(out, indent=2) + "\n")
        print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
