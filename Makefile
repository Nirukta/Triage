# Triage monorepo tasks (spec section 4). Recipes avoid shell-specific syntax so they run
# under sh (Linux/CI) and cmd.exe (Windows make without sh). No Docker is needed locally:
# Render builds the Dockerfile; integration tests use Testcontainers in CI.

PY := uv run

.PHONY: help install dev check lint typecheck test format test-integration e2e seed seed-replays \
	migrate openapi chaos eval-replay eval-live backup restore check-prereqs prereqs

help:
	@echo "install dev check lint typecheck test format test-integration e2e seed seed-replays"
	@echo "migrate openapi chaos ARGS=... eval-replay eval-live backup restore FILE=... check-prereqs"

install:
	uv sync --all-packages
	pnpm install --frozen-lockfile

# ---------------------------------------------------------------- quality gate
check: lint typecheck test

lint:
	$(PY) ruff check .
	$(PY) ruff format --check .
	pnpm lint
	pnpm format:check

typecheck:
	$(PY) pyright
	pnpm typecheck

test:
	$(PY) pytest
	pnpm test

format:
	$(PY) ruff check --fix .
	$(PY) ruff format .
	pnpm format

check-prereqs:
	$(PY) python infra/scripts/check_prereqs.py --env-file prereqs.env

prereqs: check-prereqs

# ---------------------------------------------------------------- not built yet
# Each target below is a contract from spec section 4; it fails loudly until that feature is built.

# Backend against the dev Supabase project (.env). Run `pnpm dev` in a second terminal for the
# frontends (Vite proxies /api and /quill/api to port 8000).
dev:
	$(PY) uvicorn app.main:app --reload --port 8000

test-integration:
	@echo "make test-integration: not built yet (Testcontainers tests with Postgres; they run in CI)" && exit 1

e2e:
	@echo "make e2e: not built yet (Playwright browser tests)" && exit 1

seed:
	@echo "make seed: not built yet (demo documents and users)" && exit 1

seed-replays:
	@echo "make seed-replays: not built yet (recorded investigations for the demo)" && exit 1

migrate:
	@echo "make migrate: not built yet (Alembic database migrations)" && exit 1

openapi:
	@echo "make openapi: not built yet (OpenAPI export and TypeScript clients)" && exit 1

chaos:
	@echo "make chaos: not built yet (failure-injection CLI)" && exit 1

eval-replay:
	@echo "make eval-replay: not built yet (evaluation harness)" && exit 1

eval-live:
	@echo "make eval-live: not built yet (evaluation harness)" && exit 1

backup:
	@echo "make backup: not built yet (pg_dump of the Supabase database)" && exit 1

restore:
	@echo "make restore FILE=...: not built yet (pg_restore into the dev database)" && exit 1
