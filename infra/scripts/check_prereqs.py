"""Prerequisite checker for Triage (final spec: one free Render service + Supabase).

Verifies every human-provided credential with one harmless call each and prints one line per
check. Exit code 0 only when all checks pass.

Checks (7):
  1. nvidia    - 1-token completion per NVIDIA chat alias, 1 embedding (1,024 dims) per
                 embedding alias, 1 rerank when LLM_MODEL_RERANK is set
  2. groq      - 1-token completion for fallback-chat at FALLBACK_BASE_URL
  3. grafana   - empty OTLP export with the write token; Prometheus `up` with the read token;
                 dashboard search with the SA token; Alertmanager alerts with the alerts token
  4. github    - get repo with the read token and with the deploy token
  5. slack     - auth.test with the bot token; app-level token format check
  6. supabase  - `select 1` and the `vector` extension on DATABASE_URL (dev) and
                 DATABASE_URL_PROD (prod)
  7. render    - get the service (or, before the Blueprint creates it, list owners) with the API key

Run with `make check-prereqs` (uses the uv environment: the supabase check needs asyncpg).
Secrets are never printed; error bodies are truncated and scrubbed of known secret values.

Usage:
  uv run python infra/scripts/check_prereqs.py [--env-file PATH ...] [--only nvidia,groq,...]
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import importlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

TIMEOUT_S = 30
EMBEDDING_DIM = 1024

NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_RERANK_URL = "https://ai.api.nvidia.com/v1/retrieval/{model}/reranking"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
RENDER_API = "https://api.render.com/v1"

# alias -> env var. fallback-chat runs on Groq; every other alias on NVIDIA (spec section 3).
NVIDIA_CHAT = {
    "triage-strong": "LLM_MODEL_STRONG",
    "triage-fast": "LLM_MODEL_FAST",
    "quill-chat": "LLM_MODEL_QUILL_CHAT",
}
NVIDIA_EMBED = {"quill-embed": "LLM_MODEL_EMBED", "embed-alt": "LLM_MODEL_EMBED_ALT"}

SECRET_VARS = (
    "NVIDIA_API_KEY",
    "GROQ_API_KEY",
    "GRAFANA_WRITE_TOKEN",
    "GRAFANA_READ_TOKEN",
    "GRAFANA_SA_TOKEN",
    "GRAFANA_ALERTS_TOKEN",
    "GITHUB_READ_TOKEN",
    "GITHUB_DEPLOY_TOKEN",
    "SLACK_BOT_TOKEN",
    "SLACK_APP_TOKEN",
    "SLACK_SIGNING_SECRET",
    "DATABASE_URL",
    "DATABASE_URL_PROD",
    "RENDER_API_KEY",
)


class CheckError(Exception):
    """A check failed; the message is safe to print."""


class MissingVars(CheckError):
    def __init__(self, names: list[str]) -> None:
        super().__init__("missing env vars: " + ", ".join(names))


@dataclass
class HttpResponse:
    status: int
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None


# ---------------------------------------------------------------- helpers


def load_env_file(path: str) -> None:
    """Load KEY=VALUE lines into os.environ without overriding existing values."""
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export ") :]
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            os.environ.setdefault(key, value)


def require(*names: str) -> dict[str, str]:
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise MissingVars(missing)
    return {n: os.environ[n] for n in names}


def scrub(text: str) -> str:
    """Remove any known secret value from text that might be printed."""
    for name in SECRET_VARS:
        value = os.environ.get(name)
        if value and len(value) >= 6:
            text = text.replace(value, f"[REDACTED:{name}]")
            # Database URLs: also hide the password on its own, with or without brackets,
            # because driver errors quote URL fragments rather than the whole string.
            match = re.search(r"://[^:/@]+:([^@]+)@", value)
            if match:
                password = match.group(1)
                for fragment in {password, password.strip("[]")}:
                    if len(fragment) >= 4:
                        text = text.replace(fragment, f"[REDACTED:{name}_PASSWORD]")
    return text


def basic_auth(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def host_of(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    return f"{parsed.netloc}{parsed.path}"


def http(
    method: str, url: str, headers: dict[str, str] | None = None, body: object | None = None
) -> HttpResponse:
    data = None
    all_headers = {"User-Agent": "triage-prereq-check", "Accept": "application/json"}
    all_headers.update(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        all_headers["Content-Type"] = "application/json"
    if urllib.parse.urlsplit(url).scheme != "https":
        raise CheckError(f"refusing non-https URL for {host_of(url)}")
    req = urllib.request.Request(url, data=data, headers=all_headers, method=method)  # noqa: S310 - https only
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310 - https only
            return HttpResponse(resp.status, resp.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode("utf-8", errors="replace")
        raise CheckError(f"{method} {host_of(url)} -> HTTP {exc.code}: {scrub(detail)}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CheckError(f"{method} {host_of(url)} -> {type(exc).__name__}: {scrub(str(exc))}") from None


def chat_once(base_url: str, key: str, alias: str, model: str) -> None:
    payload = http(
        "POST",
        f"{base_url.rstrip('/')}/chat/completions",
        {"Authorization": f"Bearer {key}"},
        {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1},
    ).json()
    if not isinstance(payload, dict) or not payload.get("choices"):
        raise CheckError(f"{alias} ({model}): response has no choices")


# ---------------------------------------------------------------- checks


def check_nvidia() -> str:
    env = require("NVIDIA_API_KEY", *NVIDIA_CHAT.values(), *NVIDIA_EMBED.values())
    auth = {"Authorization": f"Bearer {env['NVIDIA_API_KEY']}"}
    for alias, var in NVIDIA_CHAT.items():
        chat_once(NVIDIA_BASE_URL, env["NVIDIA_API_KEY"], alias, env[var])

    for alias, var in NVIDIA_EMBED.items():
        payload = http(
            "POST",
            f"{NVIDIA_BASE_URL}/embeddings",
            auth,
            {
                "model": env[var],
                "input": ["ping"],
                "input_type": "query",
                "dimensions": EMBEDDING_DIM,
                "encoding_format": "float",
            },
        ).json()
        dim = len(payload["data"][0]["embedding"])
        if dim != EMBEDDING_DIM:
            raise CheckError(f"{alias} ({env[var]}): {dim} dimensions, expected {EMBEDDING_DIM}")

    rerank_model = os.environ.get("LLM_MODEL_RERANK")
    if rerank_model:
        http(
            "POST",
            NVIDIA_RERANK_URL.format(model=rerank_model),
            auth,
            {"model": rerank_model, "query": {"text": "ping"}, "passages": [{"text": "pong"}]},
        )
        rerank = "rerank ok"
    else:
        rerank = "rerank not configured (needed later, for the knowledge layer)"
    return f"3 chat aliases, 2 embedding aliases at {EMBEDDING_DIM} dims, {rerank}"


def check_groq() -> str:
    env = require("GROQ_API_KEY", "LLM_MODEL_FALLBACK")
    base_url = os.environ.get("FALLBACK_BASE_URL") or GROQ_BASE_URL
    chat_once(base_url, env["GROQ_API_KEY"], "fallback-chat", env["LLM_MODEL_FALLBACK"])
    return f"fallback-chat={env['LLM_MODEL_FALLBACK']}"


def check_grafana() -> str:
    env = require(
        "GRAFANA_OTLP_ENDPOINT",
        "GRAFANA_OTLP_INSTANCE_ID",
        "GRAFANA_WRITE_TOKEN",
        "GRAFANA_PROM_URL",
        "GRAFANA_PROM_USER",
        "GRAFANA_READ_TOKEN",
        "GRAFANA_API_URL",
        "GRAFANA_SA_TOKEN",
        "GRAFANA_ALERTS_TOKEN",
    )
    # Write path: an empty OTLP/HTTP trace export, exactly how the app will send telemetry.
    otlp_auth = {"Authorization": basic_auth(env["GRAFANA_OTLP_INSTANCE_ID"], env["GRAFANA_WRITE_TOKEN"])}
    http("POST", env["GRAFANA_OTLP_ENDPOINT"].rstrip("/") + "/v1/traces", otlp_auth, {"resourceSpans": []})

    prom_url = env["GRAFANA_PROM_URL"].rstrip("/") + "/api/v1/query?query=up"
    prom_auth = {"Authorization": basic_auth(env["GRAFANA_PROM_USER"], env["GRAFANA_READ_TOKEN"])}
    payload = http("GET", prom_url, prom_auth).json()
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise CheckError("Prometheus query `up` did not return status=success")

    api_base = env["GRAFANA_API_URL"].rstrip("/")
    http("GET", api_base + "/api/search?limit=1", {"Authorization": f"Bearer {env['GRAFANA_SA_TOKEN']}"})

    # The same call the alert poller makes every 30 s (spec section 12).
    alerts_url = (
        api_base + "/api/alertmanager/grafana/api/v2/alerts?active=true&silenced=false&inhibited=false"
    )
    alerts = http("GET", alerts_url, {"Authorization": f"Bearer {env['GRAFANA_ALERTS_TOKEN']}"}).json()
    if not isinstance(alerts, list):
        raise CheckError("Alertmanager alerts API did not return a list")
    return "OTLP write ok, prom `up` ok, SA token ok, alerts API ok"


def check_github() -> str:
    env = require("GITHUB_REPO", "GITHUB_READ_TOKEN", "GITHUB_DEPLOY_TOKEN")
    if env["GITHUB_REPO"].count("/") != 1:
        raise CheckError("GITHUB_REPO must be 'owner/name'")
    url = f"https://api.github.com/repos/{env['GITHUB_REPO']}"
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    for var in ("GITHUB_READ_TOKEN", "GITHUB_DEPLOY_TOKEN"):
        payload = http("GET", url, {**headers, "Authorization": f"Bearer {env[var]}"}).json()
        if not isinstance(payload, dict) or "full_name" not in payload:
            raise CheckError(f"{var}: unexpected repo response")
    return f"repo {env['GITHUB_REPO']} readable with both tokens"


def check_slack() -> str:
    env = require("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_SIGNING_SECRET", "SLACK_INCIDENTS_CHANNEL")
    if not env["SLACK_APP_TOKEN"].startswith("xapp-"):
        raise CheckError("SLACK_APP_TOKEN must be an app-level token (xapp-...)")
    payload = http(
        "POST", "https://slack.com/api/auth.test", {"Authorization": f"Bearer {env['SLACK_BOT_TOKEN']}"}, {}
    ).json()
    if not isinstance(payload, dict) or not payload.get("ok"):
        err = payload.get("error") if isinstance(payload, dict) else "bad response"
        raise CheckError(f"auth.test failed: {err}")
    return f"auth.test ok (team {payload.get('team')}, bot {payload.get('user')})"


async def _probe_postgres(dsn: str) -> str:
    try:
        asyncpg: Any = importlib.import_module("asyncpg")
    except ImportError:
        raise CheckError("asyncpg not installed; run via `make check-prereqs` (uv environment)") from None
    try:
        conn = await asyncpg.connect(dsn, timeout=TIMEOUT_S, statement_cache_size=0)
    except Exception as exc:
        raise CheckError(f"connect failed: {type(exc).__name__}: {scrub(str(exc))[:200]}") from None
    try:
        await conn.fetchval("select 1")
        version = await conn.fetchval("select extversion from pg_extension where extname = 'vector'")
    finally:
        await conn.close()
    if version is None:
        raise CheckError("the `vector` extension is not enabled (Database > Extensions > vector)")
    return f"vector {version}"


def check_supabase() -> str:
    env = require("DATABASE_URL", "DATABASE_URL_PROD")
    if env["DATABASE_URL"] == env["DATABASE_URL_PROD"]:
        raise CheckError("DATABASE_URL (dev) and DATABASE_URL_PROD must be different projects")
    results: list[str] = []
    for var in ("DATABASE_URL", "DATABASE_URL_PROD"):
        try:
            results.append(
                f"{'dev' if var == 'DATABASE_URL' else 'prod'}: {asyncio.run(_probe_postgres(env[var]))}"
            )
        except CheckError as exc:
            raise CheckError(f"{var}: {exc}") from None
    return ", ".join(results)


def check_render() -> str:
    env = require("RENDER_API_KEY")
    auth = {"Authorization": f"Bearer {env['RENDER_API_KEY']}"}
    service_id = os.environ.get("RENDER_SERVICE_ID")
    if not service_id:
        owners = http("GET", f"{RENDER_API}/owners?limit=1", auth).json()
        if not isinstance(owners, list):
            raise CheckError("unexpected owners response")
        return "API key ok (RENDER_SERVICE_ID not set yet: the Blueprint is created when deploying)"
    service = http("GET", f"{RENDER_API}/services/{service_id}", auth).json()
    if not isinstance(service, dict) or "name" not in service:
        raise CheckError("unexpected service response")
    return f"service {service['name']} ({service.get('type')})"


CHECKS: dict[str, Callable[[], str]] = {
    "nvidia": check_nvidia,
    "groq": check_groq,
    "grafana": check_grafana,
    "github": check_github,
    "slack": check_slack,
    "supabase": check_supabase,
    "render": check_render,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--env-file", action="append", default=[], help="KEY=VALUE file to load (repeatable)")
    parser.add_argument("--only", default="", help="comma-separated subset of: " + ",".join(CHECKS))
    args = parser.parse_args(argv)

    for path in args.env_file:
        load_env_file(path)

    selected = [c.strip() for c in args.only.split(",") if c.strip()] or list(CHECKS)
    unknown = [c for c in selected if c not in CHECKS]
    if unknown:
        parser.error(f"unknown checks: {', '.join(unknown)}")

    failures = 0
    for name in selected:
        try:
            detail = CHECKS[name]()
            print(f"OK    {name:<9} {detail}")
        except CheckError as exc:
            failures += 1
            print(f"FAIL  {name:<9} {exc}")
        except Exception as exc:
            failures += 1
            print(f"FAIL  {name:<9} unexpected {type(exc).__name__}: {scrub(str(exc))[:200]}")

    passed = len(selected) - failures
    print(f"\n{passed}/{len(selected)} checks OK")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
