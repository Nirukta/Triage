"""Embeddings come from NVIDIA's API (final spec section 3): 1,024 dimensions, budgeted, priced."""

from __future__ import annotations

import json
import math

import httpx
import pytest
import respx

from app.common.errors import ConfigError, QuotaExhausted
from app.common.llm import EMBEDDING_DIM, InMemoryBudgetStore, LLMCallError, LLMClient
from app.common.settings import LLMSettings

from .conftest import EMBED, EMBED_ALT, NVIDIA_EMBED_URL, SleepRecorder, embed_response, make_client


@respx.mock
async def test_quill_embed_returns_vectors_in_input_order(client: LLMClient) -> None:
    respx.post(NVIDIA_EMBED_URL).mock(return_value=httpx.Response(200, json=embed_response(3)))
    result = await client.embed("quill-embed", ["a", "b", "c"])
    assert result.model == EMBED
    assert [v[0] for v in result.vectors] == [0.0, 1.0, 2.0]
    assert all(len(v) == EMBEDDING_DIM for v in result.vectors)
    assert result.attempts == 1


@respx.mock
async def test_request_asks_for_the_dimension_and_input_type(client: LLMClient) -> None:
    route = respx.post(NVIDIA_EMBED_URL).mock(return_value=httpx.Response(200, json=embed_response(1)))
    await client.embed("embed-alt", ["what is redis?"], input_type="query")
    body = json.loads(route.calls.last.request.content)
    assert body["model"] == EMBED_ALT
    assert body["dimensions"] == EMBEDDING_DIM
    assert body["input_type"] == "query"
    assert body["encoding_format"] == "float"
    assert route.calls.last.request.headers["authorization"] == "Bearer test-nvidia-key"


@respx.mock
async def test_passages_are_the_default_input_type(client: LLMClient) -> None:
    route = respx.post(NVIDIA_EMBED_URL).mock(return_value=httpx.Response(200, json=embed_response(1)))
    await client.embed("quill-embed", ["chunk text"])
    assert json.loads(route.calls.last.request.content)["input_type"] == "passage"


@respx.mock
async def test_embedding_cost_uses_input_tokens(client: LLMClient) -> None:
    respx.post(NVIDIA_EMBED_URL).mock(return_value=httpx.Response(200, json=embed_response(1, tokens=500)))
    result = await client.embed("quill-embed", ["x"])
    assert result.tokens_in == 500
    assert math.isclose(result.cost_usd, 500 * 0.02 / 1_000_000)


@respx.mock
async def test_wrong_dimension_is_rejected(client: LLMClient) -> None:
    respx.post(NVIDIA_EMBED_URL).mock(return_value=httpx.Response(200, json=embed_response(1, dim=768)))
    with pytest.raises(ConfigError, match="768"):
        await client.embed("quill-embed", ["x"])


@respx.mock
async def test_embeddings_are_retried_like_chat(client: LLMClient, sleeps: SleepRecorder) -> None:
    route = respx.post(NVIDIA_EMBED_URL).mock(
        side_effect=[httpx.Response(429, json={}), httpx.Response(200, json=embed_response(1))]
    )
    result = await client.embed("quill-embed", ["x"])
    assert route.call_count == 2
    assert result.attempts == 2
    assert sleeps.delays == [1.0]


@respx.mock
async def test_embedding_client_errors_are_not_retried(client: LLMClient, sleeps: SleepRecorder) -> None:
    route = respx.post(NVIDIA_EMBED_URL).mock(return_value=httpx.Response(400, json={}))
    with pytest.raises(LLMCallError):
        await client.embed("quill-embed", ["x"])
    assert route.call_count == 1
    assert sleeps.delays == []


@respx.mock
async def test_embeddings_consume_their_alias_budget(
    llm_settings: LLMSettings, sleeps: SleepRecorder
) -> None:
    """NVIDIA's free limit counts embeddings too (spec section 3)."""
    settings = llm_settings.model_copy(update={"llm_daily_request_budgets": {"quill-embed": 1}})
    client = make_client(settings, InMemoryBudgetStore(), sleeps)
    route = respx.post(NVIDIA_EMBED_URL).mock(return_value=httpx.Response(200, json=embed_response(1)))
    await client.embed("quill-embed", ["x"])
    with pytest.raises(QuotaExhausted):
        await client.embed("quill-embed", ["x"])
    assert route.call_count == 1


async def test_chat_alias_cannot_embed(client: LLMClient) -> None:
    with pytest.raises(ConfigError, match="not an embedding alias"):
        await client.embed("quill-chat", ["x"])


async def test_embedding_alias_cannot_chat(client: LLMClient) -> None:
    with pytest.raises(ConfigError, match="not a chat alias"):
        await client.chat("quill-embed", [{"role": "user", "content": "x"}], feature="chat")
