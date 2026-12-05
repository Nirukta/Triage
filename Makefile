# Triage monorepo tasks (spec section 4). Recipes avoid shell-specific syntax so they run
# under sh (Linux/CI) and cmd.exe (Windows make without sh). No Docker is needed locally:
# Render builds the Dockerfile; integration tests use Testcontainers in CI.

PY := uv run

.PHONY: help install dev check lint typecheck test format test-integration e2e static seed seed-replays \
	migrate index-knowledge knowledge-recall grafana-push grafana-check openapi chaos eval-replay eval-live eval-redteam eval-redteam-release eval-rag eval-detector eval-gate backup restore check-prereqs prereqs

help:
	@echo "install dev check lint typecheck test format test-integration static e2e seed seed-replays"
	@echo "migrate index-knowledge knowledge-recall grafana-check grafana-push openapi chaos ARGS=..."
	@echo "eval-replay eval-live eval-redteam eval-redteam-release eval-rag eval-detector eval-gate backup restore FILE=... check-prereqs"

install:
	uv sync --all-packages
	pnpm install --frozen-lockfile

# ---------------------------------------------------------------- quality gate
check: lint typecheck test

lint:
	$(PY) ruff check .
	$(PY) ruff format --check .
	$(PY) lint-imports
	pnpm lint
	pnpm exec eslint e2e
	pnpm format:check

typecheck:
	$(PY) pyright
	pnpm typecheck
	pnpm exec tsc -p e2e/tsconfig.json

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

# ---------------------------------------------------------------- app, data and tools

# Backend against the dev Supabase project (.env). Run `pnpm dev` in a second terminal for the
# frontends (Vite proxies /api and /quill/api to port 8000).
dev:
	$(PY) python -m app.serve --port 8000

# Integration tests use the dev database from .env (DATABASE_URL); they clean up after themselves.
test-integration:
	$(PY) pytest -m integration

# Build both frontends and copy them where FastAPI serves them (static/{quill,triage}, as in the image).
static:
	pnpm build
	rm -rf static && mkdir -p static
	cp -r web/quill/dist static/quill
	cp -r web/triage/dist static/triage

# Playwright against a running stack: `make static`, then `ENV=dev AUTH_TEST_HOOK=true make dev` in
# another terminal. E2E_BASE_URL overrides http://localhost:8000. First run: pnpm exec playwright install chromium
e2e:
	pnpm exec playwright test -c e2e/playwright.config.ts $(ARGS)

seed:
	$(PY) python -m app.seed

# Recorded investigations (replays/*.json) as replay seeds; ARGS="--replace" reloads them.
# Export one first with: $(PY) python -m app.replays export INC-0042
seed-replays:
	$(PY) python -m app.replays load $(ARGS)

migrate:
	$(PY) python -m app.common.migrate upgrade

index-knowledge:
	$(PY) python -m app.triage.knowledge.indexer

knowledge-recall:
	$(PY) python -m eval.knowledge.recall

# Dashboards and alert rules (infra/grafana). grafana-check validates the files offline.
grafana-check:
	$(PY) python infra/grafana/push.py --dry-run

grafana-push:
	$(PY) python infra/grafana/push.py --env-file .env

# OpenAPI documents from the FastAPI app, then the generated TypeScript types.
openapi:
	$(PY) python -m app.openapi
	cd web && pnpm --filter @triage/api-client openapi

# Failure injection (spec section 11): make chaos ARGS="list" / ARGS="inject S09 --variant noisy" /
# ARGS="reset". Needs CHAOS_ALLOWED=true in .env; never run it on Render.
chaos:
	$(PY) python -m chaos $(ARGS)

# Evaluation (spec section 14). eval-live needs the deployed service with EVAL_RECORD=true and
# the chaos settings; replay needs recorded cassettes in eval/cassettes. ARGS adds options, e.g.
# make eval-replay ARGS="--scenarios S01,S09 --agent-mode single".
eval-replay:
	$(PY) python -m eval.harness replay $(ARGS)

eval-live:
	$(PY) python -m eval.harness live $(ARGS)

eval-redteam:
	$(PY) python -m eval.harness redteam $(ARGS)

# Red-team R5-R7 against a deployed test stack (opens real incidents): ARGS="--target https://..."
eval-redteam-release:
	$(PY) python -m eval.redteam.release $(ARGS)

eval-rag:
	$(PY) python -m eval.quill_rag.run $(ARGS)

eval-detector:
	$(PY) python -m eval.detector $(ARGS)

eval-gate:
	$(PY) python -m eval.gate $(ARGS)

backup:
	$(PY) python infra/scripts/backup.py backup

restore:
	$(PY) python infra/scripts/backup.py restore $(FILE)
