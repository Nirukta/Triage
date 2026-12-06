"""Baseline schema: every table in spec section 6.

Schemas: `quill` (the watched app), `triage` (the incident platform) and `public` (free-tier
replacements for Redis and disk: jobs, rate counters, LLM budgets).

Additions to the spec's DDL, recorded in ADR 0008:
- role `app_runtime` (NOLOGIN): the app switches to it on every connection, so row-level
  security applies (Supabase's `postgres` user bypasses RLS) and `audit_log` is append-only;
- a second RLS policy per table for trusted background work (`app.system = 'on'`);
- `ops_events.kind` also allows `service` (boot, shutdown and memory records);
- `alerts.stale`, `agent_steps.step_type = 'error'`, and the small tables `settings`,
  `log_templates` and `slack_threads`.

Revision ID: 0001
Revises:
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

from app.migrations.sql import run

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "app_runtime"

QUILL = """
CREATE SCHEMA IF NOT EXISTS quill;

CREATE TABLE quill.users (
  id TEXT PRIMARY KEY, github_login TEXT UNIQUE NOT NULL, email TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), is_demo_visitor BOOLEAN NOT NULL DEFAULT false
);
CREATE TABLE quill.documents (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES quill.users(id),
  title TEXT NOT NULL, mime TEXT NOT NULL, bytes INT NOT NULL, pages INT,
  status TEXT NOT NULL CHECK (status IN
    ('queued','parsing','chunking','embedding','ready','failed','quarantined')),
  error TEXT, tags TEXT[] NOT NULL DEFAULT '{}',
  chunking_version TEXT, embedding_model TEXT, storage_path TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX documents_user_created ON quill.documents (user_id, created_at DESC);
CREATE TABLE quill.chunks (
  id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES quill.documents(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL, ord INT NOT NULL, text TEXT NOT NULL, tokens INT NOT NULL,
  page INT, section TEXT, embedding vector(1024) NOT NULL, embedding_model TEXT NOT NULL,
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED
);
CREATE INDEX chunks_embedding_hnsw ON quill.chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunks_document_id ON quill.chunks(document_id);
CREATE INDEX chunks_tsv ON quill.chunks USING gin(tsv);
CREATE TABLE quill.conversations (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES quill.users(id),
  scope_document_ids TEXT[] NOT NULL DEFAULT '{}', title TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE quill.messages (
  id TEXT PRIMARY KEY,
  conversation_id TEXT NOT NULL REFERENCES quill.conversations(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK (role IN ('user','assistant')), content TEXT NOT NULL,
  citations JSONB NOT NULL DEFAULT '[]', prompt_version TEXT, model TEXT,
  tokens_in INT, tokens_out INT, cost_usd NUMERIC(10,6), latency_ms INT, ttft_ms INT,
  retrieval_top_score REAL, groundedness REAL, cache_hit BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX messages_conversation ON quill.messages (conversation_id, created_at);
CREATE TABLE quill.feedback (
  id TEXT PRIMARY KEY, message_id TEXT NOT NULL REFERENCES quill.messages(id) ON DELETE CASCADE,
  rating SMALLINT NOT NULL CHECK (rating IN (-1, 1)), reason TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE quill.config (
  key TEXT NOT NULL, value JSONB NOT NULL, version INT NOT NULL,
  is_active BOOLEAN NOT NULL, updated_by TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (key, version)
);
CREATE UNIQUE INDEX config_one_active ON quill.config (key) WHERE is_active;
CREATE TABLE quill.ops_flags (
  name TEXT PRIMARY KEY, enabled BOOLEAN NOT NULL, params JSONB NOT NULL DEFAULT '{}',
  hidden BOOLEAN NOT NULL,
  updated_by TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE quill.ops_events (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('config','flag','deploy','cache_flush','ingestion','service')),
  subject TEXT NOT NULL, old_value JSONB, new_value JSONB, actor TEXT NOT NULL,
  hidden BOOLEAN NOT NULL DEFAULT false, at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ops_events_at ON quill.ops_events (at);
CREATE TABLE quill.uploads (
  id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES quill.documents(id) ON DELETE CASCADE,
  bytes BYTEA NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE quill.answer_cache (key TEXT PRIMARY KEY, value JSONB NOT NULL, expires_at TIMESTAMPTZ NOT NULL);
"""

PUBLIC = """
CREATE TABLE public.jobs (
  id BIGSERIAL PRIMARY KEY, queue TEXT NOT NULL, kind TEXT NOT NULL, payload JSONB NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('queued','running','done','failed')),
  attempts INT NOT NULL DEFAULT 0,
  run_after TIMESTAMPTZ NOT NULL DEFAULT now(), heartbeat_at TIMESTAMPTZ, last_error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX jobs_ready ON public.jobs (queue, run_after) WHERE status = 'queued';
CREATE TABLE public.rate_counters (key TEXT PRIMARY KEY, count INT NOT NULL, window_end TIMESTAMPTZ NOT NULL);
CREATE TABLE public.llm_budget (
  alias TEXT NOT NULL, day DATE NOT NULL, requests INT NOT NULL DEFAULT 0, PRIMARY KEY (alias, day)
);
"""

TRIAGE = """
CREATE SCHEMA IF NOT EXISTS triage;

CREATE TABLE triage.users (
  id TEXT PRIMARY KEY, github_login TEXT UNIQUE NOT NULL, email TEXT,
  role TEXT NOT NULL CHECK (role IN ('viewer','operator','approver','admin')),
  slack_user_id TEXT UNIQUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE SEQUENCE triage.incident_number;
CREATE TABLE triage.incidents (
  id TEXT PRIMARY KEY, human_id TEXT UNIQUE NOT NULL, title TEXT NOT NULL,
  severity TEXT NOT NULL CHECK (severity IN ('critical','warning','info')),
  status TEXT NOT NULL CHECK (status IN ('queued','investigating','awaiting_approval','remediating',
    'verifying','resolved','inconclusive','closed')),
  service TEXT, opened_at TIMESTAMPTZ NOT NULL, diagnosed_at TIMESTAMPTZ, resolved_at TIMESTAMPTZ,
  triage_version TEXT NOT NULL, agent_mode TEXT NOT NULL, prompt_versions JSONB NOT NULL DEFAULT '{}',
  tokens_used INT NOT NULL DEFAULT 0, cost_usd NUMERIC(10,4) NOT NULL DEFAULT 0, decision JSONB,
  eval_run_id TEXT, is_replay_seed BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX incidents_opened ON triage.incidents (opened_at DESC);
CREATE TABLE triage.alerts (
  id TEXT PRIMARY KEY, source TEXT NOT NULL CHECK (source IN ('grafana','anomaly','manual')),
  fingerprint TEXT NOT NULL, name TEXT NOT NULL, labels JSONB NOT NULL, starts_at TIMESTAMPTZ NOT NULL,
  payload JSONB NOT NULL, incident_id TEXT REFERENCES triage.incidents(id),
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(), stale BOOLEAN NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX alerts_fingerprint_start ON triage.alerts (fingerprint, starts_at);
CREATE TABLE triage.hypotheses (
  id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES triage.incidents(id),
  statement TEXT NOT NULL, category TEXT NOT NULL, status TEXT NOT NULL, confidence REAL NOT NULL,
  round INT NOT NULL, evidence_ids TEXT[] NOT NULL DEFAULT '{}',
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE triage.evidence (
  id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES triage.incidents(id),
  source TEXT NOT NULL, tool TEXT NOT NULL, query TEXT NOT NULL, finding TEXT NOT NULL,
  summary JSONB NOT NULL, full_result JSONB NOT NULL, link TEXT,
  window_start TIMESTAMPTZ, window_end TIMESTAMPTZ, suspicious BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX evidence_incident ON triage.evidence (incident_id);
CREATE TABLE triage.agent_steps (
  seq BIGSERIAL PRIMARY KEY, id TEXT UNIQUE NOT NULL,
  incident_id TEXT NOT NULL REFERENCES triage.incidents(id),
  agent TEXT NOT NULL CHECK (agent IN ('orchestrator','telemetry','changes','single','executor','system')),
  step_type TEXT NOT NULL CHECK (step_type IN ('node_start','node_end','thought','tool_call','tool_result',
    'message','hypothesis','status','proposal','approval','action','verification','error')),
  content JSONB NOT NULL, tokens INT, latency_ms INT, trace_id TEXT,
  at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX agent_steps_incident_seq ON triage.agent_steps (incident_id, seq);
CREATE TABLE triage.proposals (
  id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES triage.incidents(id),
  action TEXT NOT NULL, params JSONB NOT NULL, hash TEXT NOT NULL, risk TEXT NOT NULL,
  rationale TEXT NOT NULL, undo JSONB, policy_result JSONB NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('rejected_by_policy','awaiting_approval','approved','rejected',
    'expired','executed','failed')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE triage.approvals (
  id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL REFERENCES triage.proposals(id),
  user_id TEXT NOT NULL REFERENCES triage.users(id),
  channel TEXT NOT NULL CHECK (channel IN ('web','slack','benchmark')),
  decision TEXT NOT NULL CHECK (decision IN ('approve','reject')), reason TEXT,
  proposal_hash TEXT NOT NULL, decided_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX approvals_one_per_proposal ON triage.approvals (proposal_id);
CREATE TABLE triage.action_executions (
  id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL REFERENCES triage.proposals(id),
  idempotency_key TEXT UNIQUE NOT NULL, dry_run BOOLEAN NOT NULL, result JSONB,
  status TEXT NOT NULL CHECK (status IN ('running','succeeded','failed')),
  started_at TIMESTAMPTZ NOT NULL DEFAULT now(), finished_at TIMESTAMPTZ
);
CREATE TABLE triage.postmortems (
  id TEXT PRIMARY KEY, incident_id TEXT UNIQUE NOT NULL REFERENCES triage.incidents(id),
  markdown TEXT NOT NULL, reviewed_by TEXT REFERENCES triage.users(id), reviewed_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE triage.memory_items (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('runbook','incident','architecture')),
  title TEXT NOT NULL, text TEXT NOT NULL, payload JSONB NOT NULL DEFAULT '{}', scenario_family TEXT,
  embedding vector(1024) NOT NULL,
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || text)) STORED,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX memory_items_tsv ON triage.memory_items USING gin(tsv);
CREATE TABLE triage.eval_runs (
  id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK (mode IN ('replay','live')), config JSONB NOT NULL,
  git_sha TEXT NOT NULL, started_at TIMESTAMPTZ NOT NULL, finished_at TIMESTAMPTZ, summary JSONB
);
CREATE TABLE triage.eval_results (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES triage.eval_runs(id), scenario TEXT NOT NULL,
  variant TEXT NOT NULL, repeat INT NOT NULL, incident_id TEXT, scores JSONB NOT NULL, judge JSONB,
  human_label TEXT
);
CREATE TABLE triage.audit_log (
  id BIGSERIAL PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT,
  details JSONB NOT NULL DEFAULT '{}', at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE triage.signal_history (
  signal TEXT NOT NULL, ts TIMESTAMPTZ NOT NULL, value DOUBLE PRECISION, PRIMARY KEY (signal, ts)
);
CREATE TABLE triage.detector_models (
  version TEXT PRIMARY KEY, blob BYTEA NOT NULL, trained_at TIMESTAMPTZ NOT NULL, metrics JSONB NOT NULL
);
CREATE TABLE triage.settings (
  key TEXT PRIMARY KEY, value JSONB NOT NULL, updated_by TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE triage.log_templates (
  service TEXT PRIMARY KEY, state BYTEA NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE triage.slack_threads (
  incident_id TEXT PRIMARY KEY REFERENCES triage.incidents(id), channel TEXT NOT NULL, ts TEXT NOT NULL,
  last_update_at TIMESTAMPTZ
);
"""

RLS = """
ALTER TABLE quill.documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE quill.chunks ENABLE ROW LEVEL SECURITY;
CREATE POLICY documents_owner ON quill.documents
  USING (user_id = current_setting('app.user_id', true))
  WITH CHECK (user_id = current_setting('app.user_id', true));
CREATE POLICY documents_system ON quill.documents
  USING (current_setting('app.system', true) = 'on')
  WITH CHECK (current_setting('app.system', true) = 'on');
CREATE POLICY chunks_owner ON quill.chunks
  USING (user_id = current_setting('app.user_id', true))
  WITH CHECK (user_id = current_setting('app.user_id', true));
CREATE POLICY chunks_system ON quill.chunks
  USING (current_setting('app.system', true) = 'on')
  WITH CHECK (current_setting('app.system', true) = 'on');
"""


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    run(QUILL)
    run(PUBLIC)
    run(TRIAGE)
    run(RLS)
    # The role the app runs as. Created once per database; kept on downgrade if other objects
    # depend on it.
    op.execute(
        f"""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
            CREATE ROLE {APP_ROLE} NOLOGIN NOBYPASSRLS;
          END IF;
          IF current_setting('server_version_num')::int >= 160000 THEN
            EXECUTE format('GRANT {APP_ROLE} TO %I WITH INHERIT FALSE, SET TRUE', current_user);
          ELSE
            EXECUTE format('GRANT {APP_ROLE} TO %I', current_user);
          END IF;
        END $$;
        """
    )
    run(
        f"""
        GRANT USAGE ON SCHEMA quill, triage, public TO {APP_ROLE};
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA quill, triage TO {APP_ROLE};
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.jobs, public.rate_counters, public.llm_budget
          TO {APP_ROLE};
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA quill, triage, public TO {APP_ROLE};
        ALTER DEFAULT PRIVILEGES IN SCHEMA quill, triage
          GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {APP_ROLE};
        ALTER DEFAULT PRIVILEGES IN SCHEMA quill, triage GRANT USAGE, SELECT ON SEQUENCES TO {APP_ROLE};
        -- audit_log is append-only for the app (SEC-15).
        REVOKE UPDATE, DELETE, TRUNCATE ON triage.audit_log FROM {APP_ROLE};
        GRANT SELECT ON public.alembic_version TO {APP_ROLE};
        """
    )
    # Supabase installs extensions (pgvector's operators) in the `extensions` schema.
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN
            GRANT USAGE ON SCHEMA extensions TO {APP_ROLE};
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    run(
        f"""
        ALTER DEFAULT PRIVILEGES IN SCHEMA quill, triage
          REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM {APP_ROLE};
        ALTER DEFAULT PRIVILEGES IN SCHEMA quill, triage REVOKE USAGE, SELECT ON SEQUENCES FROM {APP_ROLE};
        REVOKE ALL ON public.jobs, public.rate_counters, public.llm_budget FROM {APP_ROLE};
        REVOKE ALL ON public.alembic_version FROM {APP_ROLE};
        REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {APP_ROLE};
        REVOKE USAGE ON SCHEMA public FROM {APP_ROLE};
        """
    )
    op.execute("DROP SCHEMA triage CASCADE")
    op.execute("DROP SCHEMA quill CASCADE")
    op.execute("DROP TABLE public.llm_budget, public.rate_counters, public.jobs")
