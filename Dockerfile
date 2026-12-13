# Built by Render from GitHub (spec section 16); never built on the laptop.
# Deviations from the spec's sketch (ADR 0007): node:24 (repo needs Node >= 24 and pnpm 12),
# tsconfig.base.json copied for the web build, and the workspace members' pyproject.toml files
# copied so `uv sync --frozen` can read the workspace (their code stays out of the image).
# Base images are pinned by digest (SEC-14); Dependabot (docker ecosystem) proposes updates.

FROM node:24-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS web
WORKDIR /src
RUN corepack enable
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.base.json ./
COPY web ./web
RUN pnpm install --frozen-lockfile && pnpm turbo build --filter=quill-web --filter=triage-web

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY chaos/pyproject.toml ./chaos/pyproject.toml
COPY eval/pyproject.toml ./eval/pyproject.toml
RUN uv sync --frozen --no-dev --no-install-project --no-install-workspace
COPY app ./app
COPY --from=web /src/web/quill/dist ./static/quill
COPY --from=web /src/web/triage/dist ./static/triage
RUN useradd --create-home --uid 10001 appuser
USER 10001
CMD ["sh", "-c", "exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
