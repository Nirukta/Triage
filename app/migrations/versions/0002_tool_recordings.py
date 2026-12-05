"""Tool-call recordings for the evaluation harness (spec section 14, "Recorder and replay").

With `EVAL_RECORD=1` every MCP tool call an investigation makes is stored here; the harness turns
an incident's rows into a cassette once it has matched the incident to its chaos manifest.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from app.migrations.sql import run

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    run(
        """
        CREATE TABLE triage.tool_recordings (
          id BIGSERIAL PRIMARY KEY,
          incident_id TEXT NOT NULL REFERENCES triage.incidents(id) ON DELETE CASCADE,
          tool TEXT NOT NULL,
          args JSONB NOT NULL,
          at TIMESTAMPTZ NOT NULL DEFAULT now(),
          result TEXT NOT NULL,
          raw_result TEXT
        );
        CREATE INDEX tool_recordings_incident ON triage.tool_recordings (incident_id, id);
        """
    )


def downgrade() -> None:
    run("DROP TABLE triage.tool_recordings;")
