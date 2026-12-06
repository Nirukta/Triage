"""Retry policy: 3 retries with exponential backoff, only on 429 / 5xx / timeouts.

Requests go through the real OpenAI SDK -> provider HTTP path; respx fakes the provider.
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest
import respx

from app.common.errors import QuotaExhausted
from app.common.llm import InMemoryBudgetStore, LLMCallError, LLMClient, backoff_delay
from app.common.settings import LLMSettings

from .conftest import GROQ_CHAT_URL, NVIDIA_CHAT_URL, SleepRecorder, chat_response, make_client

MESSAGES = [{"role": "user", "content": "ping"}]


def error(status: int) -> httpx.Response:
    return httpx.Response(status, json={"object": "error", "message": f"status {status}", "type": "test"})


@pytest.mark.parametrize(
    ("alias", "url"),
    [("quill-chat", NVIDIA_CHAT_URL), ("triage-strong", NVIDIA_CHAT_URL), ("fallback-chat", GROQ_CHAT_URL)],
)
@respx.mock
async def test_providers_add_no_hidden_retries(
    client: LLMClient, sleeps: SleepRecorder, alias: str, url: str
) -> None:
    """Exactly one HTTP request per wrapper attempt, for every provider (no SDK-level retries)."""
    route = respx.post(url).mock(return_value=error(503))
    with pytest.raises(LLMCallError):
        await client.chat(alias, MESSAGES, feature="chat")
    assert route.call_count == 4
    assert sleeps.delays == [1.0, 2.0, 4.0]


@respx.mock
async def test_request_sends_the_configured_model_id_and_key(client: LLMClient) -> None:
    route = respx.post(NVIDIA_CHAT_URL).mock(return_value=httpx.Response(200, json=chat_response()))
    result = await client.chat("quill-chat", MESSAGES, feature="chat", max_tokens=5)
    request = route.calls.last.request
    assert b'"model":"nvidia/small-test"' in request.content.replace(b" ", b"")
    assert request.headers["authorization"] == "Bearer test-nvidia-key"
    assert result.model == "nvidia/small-test"


@respx.mock
async def test_fallback_chat_calls_groq_with_the_groq_key(client: LLMClient) -> None:
    route = respx.post(GROQ_CHAT_URL).mock(return_value=httpx.Response(200, json=chat_response()))
    await client.chat("fallback-chat", MESSAGES, feature="chat")
    assert route.calls.last.request.headers["authorization"] == "Bearer test-groq-key"


@respx.mock
async def test_success_on_first_attempt(client: LLMClient, sleeps: SleepRecorder) -> None:
    route = respx.post(NVIDIA_CHAT_URL).mock(return_value=httpx.Response(200, json=chat_response("hi")))
    result = await client.chat("quill-chat", MESSAGES, feature="chat")
    assert result.content == "hi"
    assert result.attempts == 1
    assert route.call_count == 1
    assert sleeps.delays == []


@respx.mock
async def test_retries_429_and_5xx_with_exponential_backoff(client: LLMClient, sleeps: SleepRecorder) -> None:
    route = respx.post(NVIDIA_CHAT_URL).mock(
        side_effect=[error(429), error(503), error(500), httpx.Response(200, json=chat_response())]
    )
    result = await client.chat("quill-chat", MESSAGES, feature="chat")
    assert result.attempts == 4
    assert route.call_count == 4
    assert sleeps.delays == [1.0, 2.0, 4.0]


@respx.mock
async def test_gives_up_after_three_retries(client: LLMClient, sleeps: SleepRecorder) -> None:
    route = respx.post(NVIDIA_CHAT_URL).mock(return_value=error(429))
    with pytest.raises(LLMCallError) as info:
        await client.chat("quill-chat", MESSAGES, feature="chat")
    assert route.call_count == 4  # 1 attempt + 3 retries
    assert sleeps.delays == [1.0, 2.0, 4.0]
    assert info.value.rate_limited is True
    assert info.value.upstream_status == 429


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
@respx.mock
async def test_client_errors_are_not_retried(client: LLMClient, sleeps: SleepRecorder, status: int) -> None:
    route = respx.post(NVIDIA_CHAT_URL).mock(return_value=error(status))
    with pytest.raises(LLMCallError) as info:
        await client.chat("quill-chat", MESSAGES, feature="chat")
    assert route.call_count == 1
    assert sleeps.delays == []
    assert info.value.rate_limited is False


@respx.mock
async def test_timeouts_are_retried(client: LLMClient, sleeps: SleepRecorder) -> None:
    route = respx.post(NVIDIA_CHAT_URL).mock(
        side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json=chat_response())]
    )
    result = await client.chat("quill-chat", MESSAGES, feature="chat")
    assert route.call_count == 2
    assert result.attempts == 2
    assert sleeps.delays == [1.0]


@respx.mock
async def test_connection_errors_are_not_retried(client: LLMClient, sleeps: SleepRecorder) -> None:
    route = respx.post(NVIDIA_CHAT_URL).mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(LLMCallError):
        await client.chat("quill-chat", MESSAGES, feature="chat")
    assert route.call_count == 1
    assert sleeps.delays == []


def test_backoff_doubles_and_caps() -> None:
    assert [backoff_delay(a) for a in range(6)] == [1.0, 2.0, 4.0, 8.0, 8.0, 8.0]


@respx.mock
async def test_quota_exhausted_is_raised_without_calling_or_retrying(
    llm_settings: LLMSettings, sleeps: SleepRecorder
) -> None:
    settings = llm_settings.model_copy(update={"llm_daily_request_budgets": {"quill-chat": 2}})
    budget = InMemoryBudgetStore()
    client = make_client(settings, budget, sleeps)
    route = respx.post(NVIDIA_CHAT_URL).mock(return_value=httpx.Response(200, json=chat_response()))

    await client.chat("quill-chat", MESSAGES, feature="chat")
    await client.chat("quill-chat", MESSAGES, feature="chat")
    with pytest.raises(QuotaExhausted) as info:
        await client.chat("quill-chat", MESSAGES, feature="chat")

    assert info.value.code == "quota_exhausted"
    assert route.call_count == 2
    assert sleeps.delays == []
    assert budget.counts == {("quill-chat", date(2026, 12, 3)): 3}


@respx.mock
async def test_every_retry_attempt_counts_against_the_budget(
    llm_settings: LLMSettings, sleeps: SleepRecorder
) -> None:
    settings = llm_settings.model_copy(update={"llm_daily_request_budgets": {"quill-chat": 2}})
    client = make_client(settings, InMemoryBudgetStore(), sleeps)
    route = respx.post(NVIDIA_CHAT_URL).mock(return_value=error(503))

    with pytest.raises(QuotaExhausted):
        await client.chat("quill-chat", MESSAGES, feature="chat")
    assert route.call_count == 2


@respx.mock
async def test_budgets_are_per_alias(llm_settings: LLMSettings, sleeps: SleepRecorder) -> None:
    settings = llm_settings.model_copy(update={"llm_daily_request_budgets": {"quill-chat": 0}})
    client = make_client(settings, InMemoryBudgetStore(), sleeps)
    respx.post(NVIDIA_CHAT_URL).mock(return_value=httpx.Response(200, json=chat_response()))

    with pytest.raises(QuotaExhausted):
        await client.chat("quill-chat", MESSAGES, feature="chat")
    result = await client.chat("triage-fast", MESSAGES, feature="judge")  # no budget configured
    assert result.attempts == 1
