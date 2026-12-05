# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
"""NVIDIA-hosted reranker (`LLM_MODEL_RERANK`). Optional: without a model the RRF order is kept."""

from __future__ import annotations

import math
from typing import Any

import httpx
from opentelemetry import trace

from app.common.logging import get_logger

log = get_logger(__name__)
tracer = trace.get_tracer("app.triage.knowledge")

RERANK_BASE = "https://ai.api.nvidia.com/v1/retrieval"
TIMEOUT_S = 15.0


def rerank_url(model: str, base: str = RERANK_BASE) -> str:
    """NVIDIA puts the model in the path with dots replaced by underscores."""
    return f"{base.rstrip('/')}/{model.replace('.', '_')}/reranking"


class Reranker:
    def __init__(
        self, model: str | None, api_key: str | None, *, http: httpx.AsyncClient | None = None
    ) -> None:
        self.model = model
        self._key = api_key
        self._http = http

    @property
    def configured(self) -> bool:
        return bool(self.model and self._key)

    async def scores(self, query: str, passages: list[str]) -> list[float] | None:
        """A 0..1 relevance score per passage (sigmoid of the logit), or None when unavailable."""
        if not self.configured or not passages or self.model is None:
            return None
        body: dict[str, Any] = {
            "model": self.model,
            "query": {"text": query},
            "passages": [{"text": p} for p in passages],
            "truncate": "END",
        }
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        with tracer.start_as_current_span("knowledge.rerank") as span:
            span.set_attributes({"gen_ai.request.model": self.model, "passages": len(passages)})
            try:
                if self._http is not None:
                    resp = await self._http.post(
                        rerank_url(self.model), json=body, headers=headers, timeout=TIMEOUT_S
                    )
                else:
                    async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
                        resp = await client.post(rerank_url(self.model), json=body, headers=headers)
                resp.raise_for_status()
                out = [0.0] * len(passages)
                for r in resp.json().get("rankings", []):
                    i = int(r["index"])
                    if 0 <= i < len(out):
                        out[i] = 1.0 / (1.0 + math.exp(-float(r["logit"])))
                return out
            except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
                log.warning("rerank_failed", error_type=type(exc).__name__)
                return None
