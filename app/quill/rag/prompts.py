"""Building chat and summary prompts from the versioned templates in quill-ops config, plus the
answer post-processing: citation extraction and the URL output filter (SEC-13)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.quill_ops.baseline import NOT_FOUND_TEXT

CITATION = re.compile(r"\[(\d{1,2})\]")
URL = re.compile(r"(?:https?://|www\.)[^\s<>\"'\)\]]+", re.IGNORECASE)
REMOVED_URL = "[link removed]"
SNIPPET_CHARS = 240


@dataclass(frozen=True)
class SourceChunk:
    chunk_id: str
    document_id: str
    document_title: str
    page: int | None
    section: str | None
    text: str
    score: float


def format_context(sources: list[SourceChunk]) -> str:
    blocks = []
    for n, s in enumerate(sources, start=1):
        where = f"page {s.page}" if s.page else (s.section or "")
        label = f'[{n}] "{s.document_title}"' + (f", {where}" if where else "")
        blocks.append(f"{label}\n{s.text}")
    return "\n\n".join(blocks)


def render_template(template: str, **values: str) -> str:
    """`str.format`-style placeholders without failing on other braces in prompt text."""
    out = template
    for key, value in values.items():
        out = out.replace("{" + key + "}", value)
    return out


def chat_messages(
    template: str, sources: list[SourceChunk], question: str, history: list[dict[str, str]]
) -> list[dict[str, Any]]:
    system = render_template(template, context=format_context(sources), not_found=NOT_FOUND_TEXT)
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    messages.extend(history[-6:])
    messages.append({"role": "user", "content": question})
    return messages


def summary_messages(template: str, title: str, context: str) -> list[dict[str, Any]]:
    system = render_template(template, title=title, context=context)
    return [{"role": "system", "content": system}, {"role": "user", "content": "Summarise this document."}]


def citations(answer: str, sources: list[SourceChunk]) -> list[dict[str, Any]]:
    """`Citation` objects for every valid `[n]` in the answer, in order of first use."""
    seen: list[int] = []
    for match in CITATION.finditer(answer):
        n = int(match.group(1))
        if 1 <= n <= len(sources) and n not in seen:
            seen.append(n)
    return [
        {
            "n": n,
            "chunk_id": sources[n - 1].chunk_id,
            "document_id": sources[n - 1].document_id,
            "document_title": sources[n - 1].document_title,
            "page": sources[n - 1].page,
            "snippet": sources[n - 1].text[:SNIPPET_CHARS],
        }
        for n in seen
    ]


def is_not_found(answer: str) -> bool:
    return NOT_FOUND_TEXT.lower().rstrip(".") in answer.lower()


def _normalise_url(url: str) -> str:
    return url.rstrip(".,;:!?").lower()


def allowed_urls(texts: list[str]) -> set[str]:
    return {_normalise_url(m.group(0)) for t in texts for m in URL.finditer(t)}


def filter_urls(answer: str, allowed: set[str]) -> tuple[str, int]:
    """Replace every URL not present in the allowed sources (SEC-13). Returns (text, removed)."""
    removed = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal removed
        url = match.group(0)
        trail = url[len(url.rstrip(".,;:!?")) :]
        if _normalise_url(url) in allowed:
            return url
        removed += 1
        return REMOVED_URL + trail

    return URL.sub(replace, answer), removed


class StreamingUrlFilter:
    """Applies `filter_urls` to a token stream: holds back the current word until it ends."""

    def __init__(self, allowed: set[str]) -> None:
        self._allowed = allowed
        self._pending = ""

    def feed(self, delta: str) -> str:
        self._pending += delta
        cut = max(self._pending.rfind(" "), self._pending.rfind("\n"))
        if cut < 0:
            return ""
        ready, self._pending = self._pending[: cut + 1], self._pending[cut + 1 :]
        return filter_urls(ready, self._allowed)[0]

    def flush(self) -> str:
        ready, self._pending = self._pending, ""
        return filter_urls(ready, self._allowed)[0]
