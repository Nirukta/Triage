"""The only way any module calls an LLM (spec section 4): a small router on the OpenAI SDK.

Responsibilities:
- Map model aliases (the only names code may use) to model IDs from settings.
- `fallback-chat` goes to Groq at `FALLBACK_BASE_URL`; every other alias, including the
  embedding aliases, goes to NVIDIA's OpenAI-compatible API. Both are plain OpenAI SDK clients.
- Retry 3 times with exponential backoff, only on 429, 5xx and timeouts. The SDK's own retries
  are off (`max_retries=0`), so one attempt is exactly one HTTP request.
- Enforce per-alias daily request budgets (Postgres table `llm_budget`) and raise
  `QuotaExhausted` instead of retrying. Every attempt counts, because each is a provider request.
- Compute a notional cost from paid list prices in `pricing.yaml`.
- Wrap each call in a GenAI span (`llm.generate` / `llm.embed`) and log one `llm_call` line;
  never prompts or outputs.

- Record `quill_llm_*` metrics for every provider request (spec section 12).
- Call an optional fault hook before each attempt. Quill installs one that reads the hidden
  chaos switches `fault_llm_429`, `fault_llm_latency` and `fault_embed_fail` (scenarios S09, S10,
  S14); the hook raises the same SDK errors a real provider would, so retries, metrics and logs
  behave exactly as in a real outage.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast

import httpx
import openai
import yaml
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionChunk
from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.errors import ConfigError, QuotaExhausted, UpstreamError
from app.common.logging import get_logger
from app.common.metrics import METRICS
from app.common.settings import NVIDIA_BASE_URL, LLMSettings

log = get_logger(__name__)
tracer = trace.get_tracer("app.common.llm")

Alias = Literal[
    "triage-strong",
    "triage-fast",
    "quill-chat",
    "quill-embed",
    "fallback-chat",
    "judge",
    "embed-alt",
    "triage-embed",
]
Provider = Literal["nvidia", "groq"]
InputType = Literal["query", "passage"]

# alias -> LLMSettings field holding its model ID. `judge` shares triage-strong's model.
ALIAS_TO_SETTING: dict[str, str] = {
    "triage-strong": "llm_model_strong",
    "judge": "llm_model_strong",
    "triage-fast": "llm_model_fast",
    "quill-chat": "llm_model_quill_chat",
    "fallback-chat": "llm_model_fallback",
    "quill-embed": "llm_model_embed",
    "embed-alt": "llm_model_embed_alt",
    # Triage's knowledge layer: the same model as quill-embed, but a separate alias so Quill's
    # fault switches and per-alias metrics never touch it.
    "triage-embed": "llm_model_embed",
}
CHAT_ALIASES = frozenset({"triage-strong", "triage-fast", "quill-chat", "fallback-chat", "judge"})
EMBED_ALIASES = frozenset({"quill-embed", "embed-alt", "triage-embed"})
GROQ_ALIASES = frozenset({"fallback-chat"})
EMBEDDING_DIM = 1024  # chunks.embedding and memory_items.embedding are vector(1024)

MAX_RETRIES = 3
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 8.0
DEFAULT_TIMEOUT_S = 60.0

PRICING_PATH = Path(__file__).with_name("pricing.yaml")

# (alias, operation "chat" | "embed") -> may sleep or raise an openai error before the request.
FaultHook = Callable[[str, str], Awaitable[None]]


def simulated_status_error(status: int, message: str) -> openai.APIStatusError:
    """An SDK error identical to a provider response with `status` (used by fault hooks)."""
    import httpx2  # the HTTP library the OpenAI SDK's error types are built on

    request = httpx2.Request("POST", "https://fault.invalid/v1")
    response = httpx2.Response(status, request=request, json={"error": {"message": message}})
    if status == 429:
        return openai.RateLimitError(message, response=response, body=None)
    return openai.InternalServerError(message, response=response, body=None)


# ---------------------------------------------------------------- aliases


def resolve_alias(alias: str, settings: LLMSettings) -> str:
    """Return the provider model ID behind `alias`."""
    setting = ALIAS_TO_SETTING.get(alias)
    if setting is None:
        raise ConfigError(f"Unknown model alias {alias!r}", {"alias": alias})
    model = cast(str | None, getattr(settings, setting))
    if not model:
        raise ConfigError(
            f"{setting.upper()} is not set (needed for alias {alias!r})",
            {"alias": alias, "env": setting.upper()},
        )
    return model


def provider_of(alias: str) -> Provider:
    return "groq" if alias in GROQ_ALIASES else "nvidia"


def make_provider_client(
    provider: Provider, settings: LLMSettings, http_client: httpx.AsyncClient | None = None
) -> AsyncOpenAI:
    """An OpenAI SDK client for one provider, with SDK retries off (ours are the only retries).

    `http_client` is for unit tests: the SDK also accepts a classic `httpx.AsyncClient`, which
    respx can intercept. Production uses the SDK's default transport.
    """
    if provider == "groq":
        key, env, base_url = settings.groq_api_key, "GROQ_API_KEY", settings.fallback_base_url
    else:
        key, env, base_url = settings.nvidia_api_key, "NVIDIA_API_KEY", NVIDIA_BASE_URL
    if key is None:
        raise ConfigError(f"{env} is not set", {"env": env})
    return AsyncOpenAI(
        api_key=key.get_secret_value(),
        base_url=base_url,
        max_retries=0,
        http_client=cast(Any, http_client),  # the SDK checks for classic httpx clients at runtime
    )


# ---------------------------------------------------------------- pricing


@dataclass(frozen=True)
class Price:
    input_per_mtok: float
    output_per_mtok: float


class PriceTable:
    def __init__(self, prices: Mapping[str, Price]) -> None:
        self._prices = dict(prices)

    @classmethod
    def load(cls, path: Path = PRICING_PATH) -> PriceTable:
        raw = cast(dict[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        models = cast(dict[str, dict[str, float]], raw.get("models") or {})
        return cls(
            {
                model: Price(float(p["input_per_mtok"]), float(p["output_per_mtok"]))
                for model, p in models.items()
            }
        )

    def cost_usd(self, model: str, tokens_in: int, tokens_out: int) -> float | None:
        """Notional cost in USD, or None when the model has no price entry."""
        price = self._prices.get(model)
        if price is None:
            return None
        return (tokens_in * price.input_per_mtok + tokens_out * price.output_per_mtok) / 1_000_000


# ---------------------------------------------------------------- budgets


class BudgetStore(Protocol):
    async def increment(self, alias: str, day: date) -> int:
        """Atomically add 1 to the (alias, day) counter and return the new value."""
        ...


class PostgresBudgetStore:
    """Counters in `llm_budget (alias, day, requests)` (spec section 6)."""

    SQL = text(
        "INSERT INTO llm_budget (alias, day, requests) VALUES (:alias, :day, 1) "
        "ON CONFLICT (alias, day) DO UPDATE SET requests = llm_budget.requests + 1 "
        "RETURNING requests"
    )

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def increment(self, alias: str, day: date) -> int:
        async with self._engine.begin() as conn:
            result = await conn.execute(self.SQL, {"alias": alias, "day": day})
            return int(result.scalar_one())


class InMemoryBudgetStore:
    """For tests and local scripts."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, date], int] = {}

    async def increment(self, alias: str, day: date) -> int:
        key = (alias, day)
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]


# ---------------------------------------------------------------- retries


class LLMCallError(UpstreamError):
    """The provider call failed after retries (or with a non-retryable error)."""

    code = "llm_call_failed"

    def __init__(self, message: str, *, status_code: int | None, rate_limited: bool, details: dict[str, Any]):
        super().__init__(message, details)
        self.upstream_status = status_code
        self.rate_limited = rate_limited


def _status_of(exc: BaseException) -> int | None:
    return exc.status_code if isinstance(exc, openai.APIStatusError) else None


def _exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def is_timeout(exc: BaseException) -> bool:
    timeouts = (TimeoutError, httpx.TimeoutException, openai.APITimeoutError)
    return any(isinstance(e, timeouts) for e in _exception_chain(exc))


def is_retryable(exc: BaseException) -> bool:
    """Retry only on 429, 5xx responses and timeouts (spec section 4); never on refused
    connections, DNS or TLS failures (`openai.APIConnectionError` without a timeout)."""
    if is_timeout(exc):
        return True
    status = _status_of(exc)
    return status is not None and (status == 429 or status >= 500)


def backoff_delay(attempt: int, base_s: float = BACKOFF_BASE_S, max_s: float = BACKOFF_MAX_S) -> float:
    """Delay before retry number `attempt + 1`: 1 s, 2 s, 4 s, ... capped at `max_s`."""
    return float(min(base_s * (2**attempt), max_s))


# ---------------------------------------------------------------- results


@dataclass(frozen=True)
class ChatResult:
    content: str
    alias: str
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int
    attempts: int
    raw: Any = field(repr=False, default=None)


@dataclass
class StreamStats:
    """Filled in while `chat_stream` runs; complete once the iterator is exhausted."""

    alias: str = ""
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    ttft_ms: int | None = None
    attempts: int = 0


@dataclass(frozen=True)
class EmbedResult:
    vectors: list[list[float]]
    alias: str
    model: str
    tokens_in: int
    cost_usd: float
    latency_ms: int
    attempts: int


# ---------------------------------------------------------------- client


class LLMClient:
    def __init__(
        self,
        settings: LLMSettings,
        budget: BudgetStore,
        prices: PriceTable | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_retries: int = MAX_RETRIES,
        fault_hook: FaultHook | None = None,
    ) -> None:
        self._settings = settings
        self._budget = budget
        self._prices = prices if prices is not None else PriceTable.load()
        self._http_client = http_client
        self._clients: dict[Provider, AsyncOpenAI] = {}
        self._sleep = sleep
        self._now = now
        self._max_retries = max_retries
        self._unpriced: set[str] = set()
        self.fault_hook = fault_hook

    def _apply_request_options(self, alias: str, kwargs: dict[str, Any]) -> None:
        """Per-alias extra fields (`LLM_REQUEST_OPTIONS`); provider-specific ones go in `extra_body`."""
        options = dict(self._settings.llm_request_options.get(alias) or {})
        standard = {k: options.pop(k) for k in list(options) if k in ("reasoning_effort", "top_p", "seed")}
        kwargs.update(standard)
        if options:
            kwargs["extra_body"] = {**kwargs.get("extra_body", {}), **options}

    def resolve(self, alias: str) -> str:
        return resolve_alias(alias, self._settings)

    def _client(self, alias: str) -> AsyncOpenAI:
        provider = provider_of(alias)
        if provider not in self._clients:
            self._clients[provider] = make_provider_client(provider, self._settings, self._http_client)
        return self._clients[provider]

    async def chat(
        self,
        alias: str,
        messages: Sequence[Mapping[str, Any]],
        *,
        feature: str,
        prompt_version: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        response_format: Mapping[str, Any] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> ChatResult:
        if alias not in CHAT_ALIASES:
            raise ConfigError(f"Alias {alias!r} is not a chat alias", {"alias": alias})
        model = self.resolve(alias)
        client = self._client(alias)
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [dict(m) for m in messages],
            "timeout": timeout_s,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if temperature is not None:
            kwargs["temperature"] = temperature
        if response_format is not None:
            kwargs["response_format"] = dict(response_format)
        if tools:
            kwargs["tools"] = [dict(t) for t in tools]
        self._apply_request_options(alias, kwargs)

        with tracer.start_as_current_span("llm.generate") as span:
            span.set_attributes(self._span_attributes(alias, model, "chat", feature, prompt_version))
            started = time.perf_counter()
            response, attempts = await self._call_with_retries(
                alias, model, feature, client.chat.completions.create, kwargs, prompt_version, "chat"
            )
            latency_ms = int((time.perf_counter() - started) * 1000)

            content = (response.choices[0].message.content if response.choices else None) or ""
            usage = response.usage
            tokens_in = usage.prompt_tokens if usage else 0
            tokens_out = usage.completion_tokens if usage else 0
            cost = self._cost(model, tokens_in, tokens_out)
            self._record_usage(alias, feature, prompt_version, tokens_in, tokens_out, cost, latency_ms)
            span.set_attributes(
                {
                    "gen_ai.usage.input_tokens": tokens_in,
                    "gen_ai.usage.output_tokens": tokens_out,
                    "llm.cost_usd": cost,
                    "llm.attempts": attempts,
                }
            )

        log.info(
            "llm_call",
            alias=alias,
            model=model,
            feature=feature,
            prompt_version=prompt_version,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            latency_ms=latency_ms,
            attempts=attempts,
        )
        return ChatResult(content, alias, model, tokens_in, tokens_out, cost, latency_ms, attempts, response)

    async def chat_stream(
        self,
        alias: str,
        messages: Sequence[Mapping[str, Any]],
        stats: StreamStats,
        *,
        feature: str,
        prompt_version: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> AsyncIterator[str]:
        """Stream a chat completion as text deltas. Retries happen only before the first token.

        `stats` is filled in as the stream runs (TTFT at the first token, usage at the end).
        """
        if alias not in CHAT_ALIASES:
            raise ConfigError(f"Alias {alias!r} is not a chat alias", {"alias": alias})
        model = self.resolve(alias)
        client = self._client(alias)
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [dict(m) for m in messages],
            "timeout": timeout_s,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if temperature is not None:
            kwargs["temperature"] = temperature
        self._apply_request_options(alias, kwargs)
        stats.alias, stats.model = alias, model

        with tracer.start_as_current_span("llm.generate") as span:
            span.set_attributes(self._span_attributes(alias, model, "chat", feature, prompt_version))
            started = time.perf_counter()
            created, attempts = await self._call_with_retries(
                alias, model, feature, client.chat.completions.create, kwargs, prompt_version, "chat"
            )
            stream = cast(AsyncIterator[ChatCompletionChunk], created)
            stats.attempts = attempts
            chars_out = 0
            async for chunk in stream:
                if chunk.usage is not None:
                    stats.tokens_in = chunk.usage.prompt_tokens
                    stats.tokens_out = chunk.usage.completion_tokens
                for choice in chunk.choices or []:
                    delta = choice.delta.content if choice.delta else None
                    if delta:
                        if stats.ttft_ms is None:
                            stats.ttft_ms = int((time.perf_counter() - started) * 1000)
                        chars_out += len(delta)
                        yield delta
            stats.latency_ms = int((time.perf_counter() - started) * 1000)
            if stats.tokens_out == 0 and chars_out:
                stats.tokens_out = max(1, chars_out // 4)  # provider sent no usage: estimate
            stats.cost_usd = self._cost(model, stats.tokens_in, stats.tokens_out)
            self._record_usage(
                alias,
                feature,
                prompt_version,
                stats.tokens_in,
                stats.tokens_out,
                stats.cost_usd,
                stats.latency_ms,
            )
            span.set_attributes(
                {
                    "gen_ai.usage.input_tokens": stats.tokens_in,
                    "gen_ai.usage.output_tokens": stats.tokens_out,
                    "llm.cost_usd": stats.cost_usd,
                    "llm.attempts": attempts,
                    "llm.ttft_ms": stats.ttft_ms or 0,
                }
            )
        log.info(
            "llm_call",
            alias=alias,
            model=model,
            feature=feature,
            prompt_version=prompt_version,
            tokens_in=stats.tokens_in,
            tokens_out=stats.tokens_out,
            cost_usd=stats.cost_usd,
            latency_ms=stats.latency_ms,
            ttft_ms=stats.ttft_ms,
            attempts=attempts,
        )

    async def embed(
        self,
        alias: str,
        inputs: Sequence[str],
        *,
        input_type: InputType = "passage",
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> EmbedResult:
        """Embed texts with the NVIDIA model behind `alias`, as `EMBEDDING_DIM`-long vectors.

        NVIDIA retrieval models are asymmetric: index documents with `input_type="passage"`
        and embed search queries with `input_type="query"`.
        """
        if alias not in EMBED_ALIASES:
            raise ConfigError(f"Alias {alias!r} is not an embedding alias", {"alias": alias})
        model = self.resolve(alias)
        client = self._client(alias)
        texts = list(inputs)
        kwargs: dict[str, Any] = {
            "model": model,
            "input": texts,
            "dimensions": EMBEDDING_DIM,
            "encoding_format": "float",
            "extra_body": {"input_type": input_type, "truncate": "END"},
            "timeout": timeout_s,
        }

        with tracer.start_as_current_span("llm.embed") as span:
            span.set_attributes(self._span_attributes(alias, model, "embeddings", "embed", None))
            started = time.perf_counter()
            response, attempts = await self._call_with_retries(
                alias, model, "embed", client.embeddings.create, kwargs, None, "embed"
            )
            latency_ms = int((time.perf_counter() - started) * 1000)

            vectors = [list(d.embedding) for d in sorted(response.data, key=lambda d: d.index)]
            if len(vectors) != len(texts):
                raise UpstreamError(
                    f"{model} returned {len(vectors)} vectors for {len(texts)} inputs",
                    {"alias": alias, "model": model},
                )
            bad = sorted({len(v) for v in vectors if len(v) != EMBEDDING_DIM})
            if bad:
                raise ConfigError(
                    f"{model} returned {bad}-dimensional vectors; expected {EMBEDDING_DIM}",
                    {"alias": alias, "model": model},
                )
            tokens_in = response.usage.prompt_tokens if response.usage else 0
            cost = self._cost(model, tokens_in, 0)
            METRICS.add("quill_llm_tokens", tokens_in, model=alias, feature="embed", direction="in")
            METRICS.add("quill_llm_cost_usd", cost, model=alias, feature="embed")
            span.set_attributes(
                {"gen_ai.usage.input_tokens": tokens_in, "llm.cost_usd": cost, "llm.attempts": attempts}
            )

        log.info(
            "llm_call",
            alias=alias,
            model=model,
            feature="embed",
            inputs=len(texts),
            tokens_in=tokens_in,
            cost_usd=cost,
            latency_ms=latency_ms,
            attempts=attempts,
        )
        return EmbedResult(vectors, alias, model, tokens_in, cost, latency_ms, attempts)

    # ------------------------------------------------------------ internals

    @staticmethod
    def _span_attributes(
        alias: str, model: str, operation: str, feature: str, prompt_version: str | None
    ) -> dict[str, str]:
        attrs = {
            "gen_ai.system": provider_of(alias),
            "gen_ai.operation.name": operation,
            "gen_ai.request.model": model,
            "llm.alias": alias,
            "llm.feature": feature,
        }
        if prompt_version is not None:
            attrs["llm.prompt_version"] = prompt_version
        return attrs

    def _cost(self, model: str, tokens_in: int, tokens_out: int) -> float:
        cost = self._prices.cost_usd(model, tokens_in, tokens_out)
        if cost is None:
            if model not in self._unpriced:  # once per process, so it cannot bury real warnings
                self._unpriced.add(model)
                log.warning("pricing_missing", model=model)
            return 0.0
        return cost

    @staticmethod
    def _record_usage(
        alias: str,
        feature: str,
        prompt_version: str | None,
        tokens_in: int,
        tokens_out: int,
        cost: float,
        latency_ms: int,
    ) -> None:
        pv = prompt_version or "none"
        METRICS.add(
            "quill_llm_tokens", tokens_in, model=alias, prompt_version=pv, feature=feature, direction="in"
        )
        METRICS.add(
            "quill_llm_tokens", tokens_out, model=alias, prompt_version=pv, feature=feature, direction="out"
        )
        METRICS.add("quill_llm_cost_usd", cost, model=alias, feature=feature)
        METRICS.record("quill_llm_latency", latency_ms / 1000, model=alias, feature=feature)

    async def _consume_budget(self, alias: str) -> None:
        limit = self._settings.llm_daily_request_budgets.get(alias)
        if limit is None:
            return
        count = await self._budget.increment(alias, self._now().astimezone(UTC).date())
        if count > limit:
            log.warning("llm_quota_exhausted", alias=alias, limit=limit)
            raise QuotaExhausted(
                f"Daily request budget for {alias!r} is exhausted", {"alias": alias, "limit": limit}
            )

    @staticmethod
    def _count_request(alias: str, prompt_version: str, feature: str, operation: str, outcome: str) -> None:
        if operation == "embed":
            METRICS.add("quill_embed_requests", model=alias, outcome=outcome)
        else:
            METRICS.add(
                "quill_llm_requests",
                model=alias,
                prompt_version=prompt_version,
                feature=feature,
                outcome=outcome,
            )

    async def _call_with_retries[T](
        self,
        alias: str,
        model: str,
        feature: str,
        fn: Callable[..., Awaitable[T]],
        kwargs: dict[str, Any],
        prompt_version: str | None = None,
        operation: str = "chat",
    ) -> tuple[T, int]:
        attempt = 0
        pv = prompt_version or "none"
        while True:
            await self._consume_budget(alias)  # every attempt is a provider request
            try:
                if self.fault_hook is not None:
                    await self.fault_hook(alias, operation)
                result = await fn(**kwargs)
                self._count_request(alias, pv, feature, operation, "ok")
                return result, attempt + 1
            except Exception as exc:
                status = _status_of(exc)
                rate_limited = status == 429
                self._count_request(
                    alias, pv, feature, operation, "rate_limited" if rate_limited else "error"
                )
                if rate_limited:
                    log.warning(
                        "llm_rate_limited", alias=alias, model=model, feature=feature, attempt=attempt + 1
                    )
                if not is_retryable(exc) or attempt >= self._max_retries:
                    log.error(
                        "llm_call_failed",
                        alias=alias,
                        model=model,
                        feature=feature,
                        attempts=attempt + 1,
                        status_code=status,
                        error_type=type(exc).__name__,
                    )
                    raise LLMCallError(
                        f"LLM call for {alias!r} failed: {type(exc).__name__}",
                        status_code=status,
                        rate_limited=rate_limited,
                        details={"alias": alias, "model": model, "attempts": attempt + 1, "status": status},
                    ) from exc
                await self._sleep(backoff_delay(attempt))
                attempt += 1
