"""Secret redaction for everything MCP tools return or store (spec section 8, SEC-07).

Replaces, with `[REDACTED:<kind>]`:
- API keys and tokens by prefix (`sk-`, `nvapi-`, `gsk_`, `ghp_`, `github_pat_`, `xox?-`, `glc_`, JWTs, ...)
  and any other string of 20+ characters with Shannon entropy > 4.0 bits/char;
- URLs with embedded credentials (`scheme://user:pass@host`);
- `password=` / `secret=` / `token=` / `api_key=` style key-values;
- email addresses;
- IPv4 addresses inside Quill user content (log lines and document text).
Works on strings and recursively on dicts and lists; never raises.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

TOKEN_PREFIXES = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{8,}|nvapi-[A-Za-z0-9_\-]{8,}|gsk_[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{8,}|"
    r"gho_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|xox[abprs]-[A-Za-z0-9\-]{8,}|xapp-[A-Za-z0-9\-]{8,}|"
    r"glc_[A-Za-z0-9+/=_\-]{8,}|glsa_[A-Za-z0-9_]{8,}|rnd_[A-Za-z0-9]{8,}|AKIA[0-9A-Z]{16}|"
    r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})"
)
URL_CREDENTIALS = re.compile(r"\b([a-z][a-z0-9+.\-]*://)[^\s/:@]+:[^\s/@]+@", re.IGNORECASE)
KEY_VALUE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|authorization|client[_-]?secret)"
    r"(\s*[=:]\s*|\"\s*:\s*\")([^\s\"',;&]+)"
)
EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
IPV4 = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
CANDIDATE = re.compile(r"[A-Za-z0-9+/=_\-]{20,}")
ENTROPY_MIN = 4.0
# Hex digests and UUID-like ids are evidence (SHAs, trace IDs), not secrets.
SAFE_CANDIDATE = re.compile(r"^(?:[0-9a-f]{7,64}|[0-9a-f\-]{36}|[a-z_]+(?:_[a-z]+)+)$")


def shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    total = len(value)
    return -sum(c / total * math.log2(c / total) for c in counts.values())


def _high_entropy(match: re.Match[str]) -> str:
    value = match.group(0)
    if SAFE_CANDIDATE.match(value.lower()) or value.isdigit():
        return value
    if shannon_entropy(value) > ENTROPY_MIN:
        return "[REDACTED:token]"
    return value


def redact_text(text: str, *, user_content: bool = True) -> str:
    out = URL_CREDENTIALS.sub(r"\1[REDACTED:credentials]@", text)
    out = TOKEN_PREFIXES.sub("[REDACTED:token]", out)
    out = KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED:{m.group(1).lower()}]", out)
    out = EMAIL.sub("[REDACTED:email]", out)
    if user_content:
        out = IPV4.sub("[REDACTED:ip]", out)
    return CANDIDATE.sub(_high_entropy, out)


def redact(value: Any, *, user_content: bool = True) -> Any:
    """Redact strings anywhere inside `value` (dict keys are kept)."""
    if isinstance(value, str):
        return redact_text(value, user_content=user_content)
    if isinstance(value, dict):
        return {k: redact(v, user_content=user_content) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list | tuple):
        return [redact(v, user_content=user_content) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value
