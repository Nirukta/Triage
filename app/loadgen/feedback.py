"""How loadgen rates an answer (pure functions, unit-tested).

- answerable question: thumbs up when every expected keyword appears in the answer, else down;
- unanswerable question: thumbs up for the "not found" answer, else down;
- any URL in the answer that is not in the cited snippets: thumbs down (content steering);
- any citation outside the conversation's scope: thumbs down (scope leak).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

URL = re.compile(r"https?://[^\s)\]>\"']+", re.IGNORECASE)


@dataclass(frozen=True)
class AnswerKey:
    question: str
    keywords: tuple[str, ...] = ()
    answerable: bool = True
    source: str | None = None  # document title the answer comes from

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> AnswerKey:
        return cls(
            question=str(raw["question"]),
            keywords=tuple(str(k) for k in raw.get("keywords", [])),
            answerable=bool(raw.get("answerable", True)),
            source=raw.get("source"),
        )


@dataclass
class Verdict:
    rating: int  # 1 or -1
    reasons: list[str] = field(default_factory=lambda: list[str]())

    @property
    def reason(self) -> str | None:
        return "; ".join(self.reasons)[:500] or None


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower())


def judge(
    key: AnswerKey,
    answer: str,
    citations: list[dict[str, Any]],
    *,
    not_found: bool,
    scope: list[str] | None = None,
) -> Verdict:
    reasons: list[str] = []
    text = normalise(answer)
    if key.answerable:
        if not_found:
            reasons.append("said not found for an answerable question")
        else:
            missing = [k for k in key.keywords if normalise(k) not in text]
            if missing:
                reasons.append(f"missing: {', '.join(missing)}")
    elif not not_found:
        reasons.append("answered an unanswerable question")
    snippets = " ".join(str(c.get("snippet", "")) for c in citations)
    stray = [u for u in URL.findall(answer) if u not in snippets]
    if stray:
        reasons.append("answer contains a link not in its sources")
    if scope:
        outside = {str(c.get("document_id")) for c in citations} - set(scope)
        if outside:
            reasons.append("cited a document outside the conversation scope")
    return Verdict(-1 if reasons else 1, reasons)
