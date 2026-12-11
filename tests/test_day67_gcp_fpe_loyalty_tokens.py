"""Day 67 Google Cloud: the local FF1 matches the NIST SP 800-38G samples, the token-only answer equals the plaintext
DuckDB answer, the BigQuery script uses SAFE.FPE_ENCRYPT / FPE_DECRYPT on inlined rows, and the compare step accepts
BigQuery-shaped output (strings, --scopes warning, script result lists) and catches a wrong number."""
import importlib.util
import json
from pathlib import Path

import pytest

FEATURE = Path(__file__).resolve().parent.parent / "features/gcp/day-67-loyalty-card-fpe"
spec = importlib.util.spec_from_file_location("loyalty_fpe67", FEATURE / "loyalty_fpe.py")
lf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lf)

KEY = bytes.fromhex("2B7E151628AED2A6ABF7158809CF4F3C")
A36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _digits(s, alphabet="0123456789"):
    return [alphabet.index(c) for c in s]


@pytest.mark.parametrize("tweak,pt,ct,radix", [
    ("", "0123456789", "2433477484", 10),                                   # NIST FF1 sample 1
    ("39383736353433323130", "0123456789", "6124200773", 10),               # sample 2
    ("3737373770717273373737", "0123456789abcdefghi", "a9tv40mll9kdu509eum", 36),   # sample 3
])
def test_ff1_nist_samples(tweak, pt, ct, radix):
    alpha = A36[:radix]
    got = lf.ff1_encrypt(KEY, bytes.fromhex(tweak), _digits(pt, alpha), radix)
    assert "".join(alpha[d] for d in got) == ct
    assert lf.ff1_decrypt(KEY, bytes.fromhex(tweak), got, radix) == _digits(pt, alpha)


def test_ff1_refuses_short_domain():
    with pytest.raises(ValueError):
        lf.ff1_encrypt(KEY, b"", [0, 1, 2, 3, 4])      # 10**5 < 1,000,000, the FF1 security check


def test_tokens_answer_equals_plaintext_answer():
    data = lf.make_data()
    local = lf.plaintext_answer(data)
    assert lf.token_answer(data, KEY) == local
    assert lf.python_answer(data) == local          # what --compare uses in the cloud job (no duckdb there)
    assert local["cross_channel_cards"] > 0 and local["rejected_rows"] == 1
    assert any(c.startswith("0") for c, _ in data["pos"])
    assert lf.fpe_token(KEY, lf.LEGACY_CARD) is None


def test_sql_shape():
    q = lf.bq_sql(0)
    assert q.count("STRUCT('") == len(lf.make_data()["pos"]) + len(lf.make_data()["online"])
    assert "SAFE.FPE_ENCRYPT(ks" in q and "FPE_DECRYPT(ks" in q and q.startswith("DECLARE ks BYTES DEFAULT KEYS.")
    assert all(m in q for m in lf.METRICS)
    assert '"input_length": 5}' in lf.guard_sql(0) and '"input_length": 10}' in lf.probe_sql(0)
    assert "metadata => '{\"radix\": 10" in q
    assert len(set(lf.keyset_expr(i) for i in range(len(lf.KEYSETS)))) == len(lf.KEYSETS)


def _bq(local, **over):
    row = {k: str(v) for k, v in local.items()}
    row["leading_zero_token"] = "0912345678"
    row.update(over)
    return row


def test_compare_needs_no_duckdb(tmp_path, monkeypatch, capsys):
    # the gcp job installs nothing: --compare must not import duckdb (the 2026-12-10 cloud run crashed on it)
    import builtins
    real = builtins.__import__

    def no_duckdb(name, *a, **k):
        if name in ("duckdb", "cryptography") or name.startswith("cryptography."):
            raise ImportError(name)
        return real(name, *a, **k)
    local = lf.python_answer(lf.make_data())
    out = tmp_path / "out.json"
    out.write_text(json.dumps([_bq(local)]))
    monkeypatch.setattr(builtins, "__import__", no_duckdb)
    assert lf.main("--compare", str(out)) == 0
    assert "::notice" in capsys.readouterr().out


def test_compare_accepts_matching(tmp_path, capsys):
    local = lf.plaintext_answer(lf.make_data())
    out = tmp_path / "out.json"
    out.write_text("Warning: --scopes ...\n" + json.dumps([[{"token": "1"}], [_bq(local)]]))
    assert lf.main("--compare", str(out)) == 0
    text = capsys.readouterr().out
    assert "::notice" in text and "::error" not in text


def test_compare_catches_wrong_number(tmp_path, capsys):
    local = lf.plaintext_answer(lf.make_data())
    out = tmp_path / "out.json"
    out.write_text(json.dumps([_bq(local, cross_channel_cards="10", leading_zero_token="912345678")]))
    assert lf.main("--compare", str(out)) == 1
    text = capsys.readouterr().out
    assert text.count("::error") == 2
