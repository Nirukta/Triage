"""Redaction with planted secrets (spec section 8, SEC-07)."""

from __future__ import annotations

import pytest

from app.mcp.redact import redact, redact_text, shannon_entropy

PLANTED = [
    ("key sk-abcdefghijklmnopqrstuvwx123 used", "sk-abcdefghijklmnop"),
    ("nvapi-AbCdEfGhIjKlMnOpQrStUv0123456789", "nvapi-AbCd"),
    ("gsk_A1b2C3d4E5f6G7h8I9j0K1l2", "gsk_A1b2"),
    ("token ghp_aaaaBBBBccccDDDDeeeeFFFFgggg1234", "ghp_aaaa"),
    ("github_pat_11ABCDEFG0123456789_abcdefghijklmnop", "github_pat_11"),
    ("xoxb-1234567890-abcdefghijkl", "xoxb-1234"),
    ("glc_eyJvIjoiMTIzNDU2NyIsIm4iOiJzdGFjayJ9", "glc_eyJv"),
    ("postgresql://postgres:s3cretPass@db.example.com:5432/postgres", "s3cretPass"),
    ("password=hunter2hunter2 user=x", "hunter2"),
    ('{"api_key": "abc123def456"}', "abc123def456"),
    ("contact alice@example.com today", "alice@example.com"),
    ("client 203.0.113.42 connected", "203.0.113.42"),
    ("random Zx9Qp2Lm7Rt4Wv8Ks1Hy6Jd3Nb5Fc0Ga", "Zx9Qp2Lm7Rt4Wv8Ks1Hy6Jd3Nb5Fc0Ga"),
]


@pytest.mark.parametrize(("text", "secret"), PLANTED)
def test_planted_secrets_are_removed(text: str, secret: str) -> None:
    out = redact_text(text)
    assert secret not in out
    assert "[REDACTED:" in out


@pytest.mark.parametrize(
    "safe",
    [
        "commit 3f2a9c1d4e5b6a7c8d9e0f1a2b3c4d5e6f7a8b9c",  # git SHA
        "trace 4bf92f3577b34da6a3ce929d0e0e4736",
        "id 0193b6a2-7c41-7d2e-9f3a-1b2c3d4e5f60",
        "event llm_rate_limited model=llama-3.3-70b",
        "quill_retrieval_top_score_bucket dropped",
    ],
)
def test_evidence_identifiers_survive(safe: str) -> None:
    assert redact_text(safe) == safe


def test_recursive_and_keys_kept() -> None:
    value = {"password": "x", "lines": ["ok", "token=abcdefgh12345"], "n": 3}
    out = redact(value)
    assert set(out) == {"password", "lines", "n"}
    assert out["n"] == 3
    assert "abcdefgh12345" not in str(out)


def test_ip_kept_outside_user_content() -> None:
    assert "10.0.0.1" in redact_text("host 10.0.0.1", user_content=False)


def test_entropy() -> None:
    assert shannon_entropy("aaaa") == 0
    assert shannon_entropy("Zx9Qp2Lm7Rt4Wv8Ks1Hy6Jd3Nb5Fc0Ga") > 4.0
