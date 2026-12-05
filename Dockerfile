# Built by Render from GitHub (spec section 16); never built on the laptop.
# Deviations from the spec's sketch (ADR 0007): node:24 (repo needs Node >= 24 and pnpm 12),
# tsconfig.base.json copied for the web build, and the workspace members' pyproject.toml files
# copied so `uv sync --frozen` can read the workspace (their code stays out of the image).
# TODO(v1.0): pin both base images by digest.

FROM node:24-slim AS web
WORKDIR /src
RUN corepack enable
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.base.json ./
COPY web ./web
RUN pnpm install --frozen-lockfile && pnpm turbo build --filter=quill-web --filter=triage-web

FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY chaos/pyproject.toml ./chaos/pyproject.toml
COPY eval/pyproject.toml ./eval/pyproject.toml
RUN uv sync --frozen --no-dev --no-install-project --no-install-workspace
COPY app ./app
COPY --from=web /src/web/quill/dist ./static/quill
COPY --from=web /src/web/triage/dist ./static/triage
RUN useradd --create-home appuser
USER appuser
CMD ["sh", "-c", "exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
