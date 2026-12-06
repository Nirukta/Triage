"""Knowledge layer helpers: runbook loading, query building, reranker client, incident text."""

from __future__ import annotations

import json
import re

import httpx

from app.triage.knowledge.indexer import incident_text, static_docs, title_of
from app.triage.knowledge.reranker import Reranker, rerank_url
from app.triage.knowledge.retriever import any_words

SCENARIO_ID = re.compile(r"\bS\d{2}\b")


def test_runbooks_load_with_titles_and_no_scenario_ids() -> None:
    docs = static_docs()
    runbooks = [d for d in docs if d.kind == "runbook"]
    assert 12 <= len(runbooks) <= 15
    assert any(d.kind == "architecture" for d in docs)
    for d in docs:
        assert d.title and not d.title.endswith(".md")
        assert not SCENARIO_ID.search(d.text), d.id  # written from symptoms, never from manifests
        assert "chaos" not in d.text.lower() and "fault_" not in d.text, d.id


def test_title_of() -> None:
    assert title_of("intro\n# Real title\n## sub", "x") == "Real title"
    assert title_of("no heading", "fallback") == "fallback"


def test_any_words_splits_camel_case_and_dedupes() -> None:
    q = any_words("QuillHighErrorRate high error 5xx a b")
    assert q.split(" or ") == ["quill", "high", "error", "rate"]


def test_any_words_empty() -> None:
    assert any_words("!! ??") == ""


def test_rerank_url_replaces_dots() -> None:
    assert rerank_url("nvidia/llama-3.2-nv-rerankqa-1b-v2") == (
        "https://ai.api.nvidia.com/v1/retrieval/nvidia/llama-3_2-nv-rerankqa-1b-v2/reranking"
    )


async def test_reranker_scores_and_failures() -> None:
    seen: list[dict[str, object]] = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, json={"rankings": [{"index": 1, "logit": 4.0}, {"index": 0, "logit": -4.0}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok)) as http:
        r = Reranker("m.1", "key", http=http)
        scores = await r.scores("q", ["a", "b"])
    assert scores is not None and scores[1] > 0.95 and scores[0] < 0.05
    assert seen[0]["query"] == {"text": "q"} and len(seen[0]["passages"]) == 2  # type: ignore[arg-type]

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as http:
        assert await Reranker("m", "key", http=http).scores("q", ["a"]) is None
    assert await Reranker(None, "key").scores("q", ["a"]) is None
    assert not Reranker("m", None).configured


def test_incident_text_includes_cause_and_action() -> None:
    incident = {
        "id": "i1",
        "human_id": "INC-9",
        "title": "Chat errors",
        "decision": {
            "outcome": "diagnosed",
            "summary": "A deploy broke chat.",
            "ranked": [
                {
                    "category": "code_bug",
                    "component": "quill-api",
                    "statement": "null scope",
                    "change_ref": "sha:abc1234",
                }
            ],
            "proposal": {"action": "rollback_deploy", "params": {"sha": "0001112"}},
        },
    }
    out = incident_text(incident, "# Postmortem\nbody")
    assert "INC-9" in out and "null scope" in out and "sha:abc1234" in out
    assert "rollback_deploy" in out and out.endswith("# Postmortem\nbody")
    bare = incident_text(
        {"id": "i2", "human_id": "INC-1", "title": "t", "decision": {"no_action_reason": "infra"}}, ""
    )
    assert "No action: infra" in bare
