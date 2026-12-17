"""Reading a specialist's final report without losing it to one bad word.

The fast model sometimes writes a near miss ("supported" for "supports") or one malformed item.
Strict validation rejects the whole report for that, findings included. Here known near misses are
corrected, an item that still does not validate is left out, and everything else is kept. Only a
reply with no usable JSON object raises, so the caller can ask the model again.
"""

from __future__ import annotations

import json
from typing import Any, cast

from pydantic import BaseModel, ValidationError

from app.triage.agents.llm import extract_json
from app.triage.agents.state import EvidenceReport, Hypothesis, HypothesisVerdict

VERDICTS = {
    "support": "supports",
    "supported": "supports",
    "confirms": "supports",
    "confirmed": "supports",
    "refute": "refutes",
    "refuted": "refutes",
    "contradicts": "refutes",
    "contradicted": "refutes",
    "none": "no_signal",
    "neutral": "no_signal",
    "unknown": "no_signal",
    "open": "no_signal",
    "inconclusive": "no_signal",
    "unclear": "no_signal",
}
CATEGORIES = {
    "deployment": "deploy",
    "release": "deploy",
    "configuration": "config",
    "settings": "config",
    "external": "dependency",
    "external_dependency": "dependency",
    "provider": "dependency",
    "llm_provider": "dependency",
    "infrastructure": "infra",
    "resource": "capacity",
    "resources": "capacity",
    "load": "capacity",
    "traffic": "capacity",
    "code": "code_bug",
    "bug": "code_bug",
}
REPORT_KEYS = frozenset(EvidenceReport.model_fields)


def _word(value: Any, known: dict[str, str]) -> Any:
    if not isinstance(value, str):
        return value
    word = value.strip().lower().replace(" ", "_").replace("-", "_")
    return known.get(word, word)


def _items(data: dict[str, Any], key: str) -> list[Any]:
    value = data.get(key)
    return cast(list[Any], value) if isinstance(value, list) else []


def _texts(data: dict[str, Any], key: str) -> list[str]:
    return [v if isinstance(v, str) else json.dumps(v, default=str) for v in _items(data, key) if v]


def _valid[M: BaseModel](model: type[M], raw: Any) -> M | None:
    try:
        return model.model_validate(raw)
    except ValidationError:
        return None


def _finding(raw: Any) -> dict[str, Any] | None:
    """Only the ID and the sentence matter: `clean_report` takes the rest from the tool's record."""
    if not isinstance(raw, dict):
        return None
    item = cast(dict[str, Any], raw)
    eid, finding = item.get("id") or item.get("evidence_id"), item.get("finding")
    if not isinstance(eid, str) or not isinstance(finding, str):
        return None
    return {"id": eid, "source": "metrics", "tool": "", "query": "", "finding": finding}


def _verdict(raw: Any) -> HypothesisVerdict | None:
    if not isinstance(raw, dict):
        return None
    item = cast(dict[str, Any], raw)
    return _valid(
        HypothesisVerdict,
        {"reason": "", **item, "verdict": _word(item.get("verdict"), VERDICTS)},
    )


def _hypothesis(raw: Any) -> Hypothesis | None:
    if not isinstance(raw, dict):
        return None
    item = dict(cast(dict[str, Any], raw))
    item["category"] = _word(item.get("category"), CATEGORIES)
    item["status"] = "open"  # a specialist only suggests; the orchestrator decides
    confidence = item.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, int | float) or not 0 <= confidence <= 1:
        item.pop("confidence", None)
    return _valid(Hypothesis, item)


def read_report(content: str, agent: str) -> tuple[EvidenceReport, int]:
    """The report in a model reply, and how many unreadable items were left out.

    Raises `ValueError` when the reply holds no report at all.
    """
    data = json.loads(extract_json(content))
    if not isinstance(data, dict) or not REPORT_KEYS & cast(dict[str, Any], data).keys():
        raise ValueError("the reply is not an EvidenceReport object")
    body = cast(dict[str, Any], data)
    raw = {k: _items(body, k) for k in ("findings", "verdicts", "new_hypotheses")}
    findings = [f for f in map(_finding, raw["findings"]) if f]
    verdicts = [v for v in map(_verdict, raw["verdicts"]) if v]
    hypotheses = [h for h in map(_hypothesis, raw["new_hypotheses"]) if h]
    wanted = sum(len(v) for v in raw.values())
    kept = len(findings) + len(verdicts) + len(hypotheses)
    if wanted and not kept:
        raise ValueError("no finding, verdict or hypothesis in the reply matches the schema")
    report = EvidenceReport.model_validate(
        {
            "agent": agent,
            "findings": findings,
            "verdicts": verdicts,
            "new_hypotheses": hypotheses,
            "suggested_next_checks": _texts(body, "suggested_next_checks"),
            "suspicious_content": _texts(body, "suspicious_content"),
        }
    )
    return report, wanted - kept
