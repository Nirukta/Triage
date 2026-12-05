from __future__ import annotations

import pytest

from app.common.errors import ConfigError
from app.common.llm import ALIAS_TO_SETTING, make_provider_client, provider_of, resolve_alias
from app.common.settings import LLMSettings

from .conftest import EMBED, EMBED_ALT, FALLBACK, FAST, QUILL_CHAT, STRONG


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        ("triage-strong", STRONG),
        ("triage-fast", FAST),
        ("quill-chat", QUILL_CHAT),
        ("fallback-chat", FALLBACK),
        ("quill-embed", EMBED),
        ("embed-alt", EMBED_ALT),
    ],
)
def test_alias_resolves_to_configured_model(llm_settings: LLMSettings, alias: str, expected: str) -> None:
    assert resolve_alias(alias, llm_settings) == expected


def test_judge_uses_the_same_model_as_triage_strong(llm_settings: LLMSettings) -> None:
    assert resolve_alias("judge", llm_settings) == resolve_alias("triage-strong", llm_settings)


def test_spec_aliases_are_exactly_the_known_set() -> None:
    assert set(ALIAS_TO_SETTING) == {
        "triage-strong",
        "triage-fast",
        "quill-chat",
        "quill-embed",
        "fallback-chat",
        "judge",
        "embed-alt",
        "triage-embed",  # Triage's own alias for the embedding model (ADR 0008)
    }


def test_unknown_alias_is_rejected(llm_settings: LLMSettings) -> None:
    with pytest.raises(ConfigError, match="Unknown model alias"):
        resolve_alias("gpt-whatever", llm_settings)


def test_raw_model_id_is_not_an_alias(llm_settings: LLMSettings) -> None:
    with pytest.raises(ConfigError):
        resolve_alias(QUILL_CHAT, llm_settings)


def test_missing_env_var_names_the_variable() -> None:
    with pytest.raises(ConfigError, match="LLM_MODEL_FAST is not set") as info:
        resolve_alias("triage-fast", LLMSettings())
    assert info.value.details["env"] == "LLM_MODEL_FAST"


def test_settings_read_aliases_and_budgets_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODEL_QUILL_CHAT", "nvidia/from-env")
    monkeypatch.setenv("LLM_DAILY_REQUEST_BUDGETS", '{"quill-chat": 900}')
    settings = LLMSettings()
    assert resolve_alias("quill-chat", settings) == "nvidia/from-env"
    assert settings.llm_daily_request_budgets == {"quill-chat": 900}


def test_only_fallback_chat_goes_to_groq() -> None:
    assert provider_of("fallback-chat") == "groq"
    for alias in ("triage-strong", "judge", "triage-fast", "quill-chat", "quill-embed", "embed-alt"):
        assert provider_of(alias) == "nvidia"


def test_provider_clients_use_their_own_key_and_base_url(llm_settings: LLMSettings) -> None:
    nvidia = make_provider_client("nvidia", llm_settings)
    groq = make_provider_client("groq", llm_settings)
    assert str(nvidia.base_url).rstrip("/") == "https://integrate.api.nvidia.com/v1"
    assert nvidia.api_key == "test-nvidia-key"
    assert str(groq.base_url).rstrip("/") == "https://api.groq.com/openai/v1"
    assert groq.api_key == "test-groq-key"
    assert nvidia.max_retries == 0 and groq.max_retries == 0  # retries are ours alone


def test_fallback_base_url_is_configurable(llm_settings: LLMSettings) -> None:
    """Scenario S07 deploys a wrong FALLBACK_BASE_URL default."""
    settings = llm_settings.model_copy(update={"fallback_base_url": "https://wrong.example/v1"})
    assert str(make_provider_client("groq", settings).base_url).rstrip("/") == "https://wrong.example/v1"


def test_missing_key_names_the_variable() -> None:
    with pytest.raises(ConfigError, match="NVIDIA_API_KEY is not set"):
        make_provider_client("nvidia", LLMSettings())
    with pytest.raises(ConfigError, match="GROQ_API_KEY is not set"):
        make_provider_client("groq", LLMSettings())


def test_request_options_split_standard_and_extra_body(llm_settings: LLMSettings) -> None:
    from app.common.llm import InMemoryBudgetStore, LLMClient

    settings = llm_settings.model_copy(
        update={
            "llm_request_options": {
                "triage-fast": {"reasoning_effort": "low", "chat_template_kwargs": {"enable_thinking": False}}
            }
        }
    )
    client = LLMClient(settings, InMemoryBudgetStore())
    kwargs: dict[str, object] = {"model": "m"}
    client._apply_request_options("triage-fast", kwargs)  # pyright: ignore[reportPrivateUsage]
    assert kwargs == {
        "model": "m",
        "reasoning_effort": "low",
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
    }
    other: dict[str, object] = {"model": "m"}
    client._apply_request_options("triage-strong", other)  # pyright: ignore[reportPrivateUsage]
    assert other == {"model": "m"}
