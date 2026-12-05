from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast

import httpx
import pytest
from pydantic import SecretStr

from app.common.llm import EMBEDDING_DIM, InMemoryBudgetStore, LLMClient, Price, PriceTable
from app.common.settings import LLMSettings


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail loudly if a test opens a real socket (unit tests must not call real services)."""
    import socket

    real_connect = socket.socket.connect

    def guard(sock: socket.socket, address: object) -> None:
        # Loopback is allowed: asyncio on Windows connects an internal self-pipe socket pair.
        host: object = cast(tuple[object, ...], address)[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise RuntimeError(f"unit tests must not open network connections (to {host!r})")
        real_connect(sock, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", guard)
    yield


NVIDIA_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
NVIDIA_EMBED_URL = "https://integrate.api.nvidia.com/v1/embeddings"
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
FIXED_NOW = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)

# Fake model IDs: tests never depend on which real models the human picks.
STRONG = "mistralai/strong-test"
FAST = "nvidia/fast-test"
QUILL_CHAT = "nvidia/small-test"
FALLBACK = "openai/fallback-test"
EMBED = "nvidia/embed-test"
EMBED_ALT = "nvidia/embed-alt-test"


@pytest.fixture
def llm_settings() -> LLMSettings:
    return LLMSettings(
        nvidia_api_key=SecretStr("test-nvidia-key"),
        groq_api_key=SecretStr("test-groq-key"),
        llm_model_strong=STRONG,
        llm_model_fast=FAST,
        llm_model_quill_chat=QUILL_CHAT,
        llm_model_fallback=FALLBACK,
        llm_model_embed=EMBED,
        llm_model_embed_alt=EMBED_ALT,
        llm_daily_request_budgets={},
    )


@pytest.fixture
def prices() -> PriceTable:
    return PriceTable(
        {
            QUILL_CHAT: Price(input_per_mtok=0.10, output_per_mtok=0.30),
            EMBED: Price(input_per_mtok=0.02, output_per_mtok=0.0),
        }
    )


class SleepRecorder:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


@pytest.fixture
def sleeps() -> SleepRecorder:
    return SleepRecorder()


@pytest.fixture
def budget() -> InMemoryBudgetStore:
    return InMemoryBudgetStore()


def make_client(
    settings: LLMSettings,
    budget: InMemoryBudgetStore,
    sleeps: SleepRecorder,
    prices: PriceTable | None = None,
) -> LLMClient:
    """An LLMClient on a classic httpx client, so respx fakes every provider request."""
    return LLMClient(
        settings,
        budget,
        prices if prices is not None else PriceTable({}),
        http_client=httpx.AsyncClient(),
        sleep=sleeps,
        now=lambda: FIXED_NOW,
    )


@pytest.fixture
def client(
    llm_settings: LLMSettings, budget: InMemoryBudgetStore, prices: PriceTable, sleeps: SleepRecorder
) -> LLMClient:
    return make_client(llm_settings, budget, sleeps, prices)


def chat_response(content: str = "hello", tokens_in: int = 1000, tokens_out: int = 200) -> dict[str, object]:
    return {
        "id": "cmpl-test",
        "object": "chat.completion",
        "created": 1_765_000_000,
        "model": "nvidia/small-test",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
        "usage": {
            "prompt_tokens": tokens_in,
            "completion_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
        },
    }


def embed_response(count: int, dim: int = EMBEDDING_DIM, tokens: int = 12) -> dict[str, object]:
    # Returned out of order on purpose: the client must sort by `index`.
    data = [{"object": "embedding", "index": i, "embedding": [float(i)] * dim} for i in range(count)]
    return {
        "object": "list",
        "model": "nvidia/embed-test",
        "data": list(reversed(data)),
        "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
    }
