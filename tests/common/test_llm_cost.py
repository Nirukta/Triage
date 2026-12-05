from __future__ import annotations

import math
from pathlib import Path

import httpx
import pytest
import respx

from app.common.llm import PRICING_PATH, LLMClient, Price, PriceTable

from .conftest import NVIDIA_CHAT_URL, QUILL_CHAT, chat_response


def test_cost_uses_per_million_token_prices(prices: PriceTable) -> None:
    # 1,000 in x $0.10/M + 200 out x $0.30/M = 0.0001 + 0.00006
    cost = prices.cost_usd(QUILL_CHAT, 1000, 200)
    assert cost is not None
    assert math.isclose(cost, 0.00016)


def test_zero_tokens_cost_nothing(prices: PriceTable) -> None:
    assert prices.cost_usd(QUILL_CHAT, 0, 0) == 0.0


def test_unknown_model_has_no_price(prices: PriceTable) -> None:
    assert prices.cost_usd("nvidia/not-priced", 1000, 1000) is None


def test_pricing_yaml_loads() -> None:
    PriceTable.load(PRICING_PATH)  # the committed file parses (entries are added by the human)


def test_pricing_yaml_entries_are_read(tmp_path: Path) -> None:
    path = tmp_path / "pricing.yaml"
    path.write_text("models:\n  org/m:\n    input_per_mtok: 2\n    output_per_mtok: 6\n", encoding="utf-8")
    assert PriceTable.load(path).cost_usd("org/m", 1_000_000, 1_000_000) == 8.0


def test_pricing_yaml_rejects_missing_fields(tmp_path: Path) -> None:
    bad = tmp_path / "pricing.yaml"
    bad.write_text("models:\n  m/x:\n    input_per_mtok: 1\n", encoding="utf-8")
    with pytest.raises(KeyError):
        PriceTable.load(bad)


@respx.mock
async def test_chat_result_carries_tokens_and_cost(client: LLMClient) -> None:
    respx.post(NVIDIA_CHAT_URL).mock(
        return_value=httpx.Response(200, json=chat_response(tokens_in=2000, tokens_out=500))
    )
    result = await client.chat("quill-chat", [{"role": "user", "content": "q"}], feature="chat")
    assert (result.tokens_in, result.tokens_out) == (2000, 500)
    assert math.isclose(result.cost_usd, (2000 * 0.10 + 500 * 0.30) / 1_000_000)
    assert result.model == QUILL_CHAT


@respx.mock
async def test_unpriced_model_costs_zero(client: LLMClient) -> None:
    respx.post(NVIDIA_CHAT_URL).mock(return_value=httpx.Response(200, json=chat_response()))
    result = await client.chat("triage-fast", [{"role": "user", "content": "q"}], feature="judge")
    assert result.cost_usd == 0.0


def test_price_dataclass_is_immutable() -> None:
    price = Price(1.0, 2.0)
    with pytest.raises(AttributeError):
        price.input_per_mtok = 3.0  # type: ignore[misc]
