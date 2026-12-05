"""Parameter models for every action (spec section 10, "Actions").

These check shape and static limits only. Checks that need the database (the SHA is in deploy
history, the config version exists, the document exists) are in the `allowlist` policy, which
reads them from the policy snapshot.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.triage.contracts import ActionName

MAX_REINDEX_DOCS = 200
MAX_REINDEX_AGE = timedelta(hours=48)
SHA_MIN = 7


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RollbackDeploy(_Params):
    sha: str = Field(min_length=SHA_MIN, max_length=40, pattern=r"^[0-9a-fA-F]+$")


class RevertConfig(_Params):
    key: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)


class RestartService(_Params):
    pass


class ToggleFlag(_Params):
    name: Literal["debug_logging", "ingestion_paused"]
    enabled: bool


class SwitchLlmFallback(_Params):
    enabled: bool


class FlushCache(_Params):
    namespace: Literal["answers"] = "answers"


class PauseIngestion(_Params):
    paused: bool


class QuarantineDocument(_Params):
    document_id: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="quarantined by Triage", max_length=500)


class ReindexDocuments(_Params):
    document_ids: list[str] | None = Field(default=None, max_length=MAX_REINDEX_DOCS)
    changed_since: datetime | None = None

    @field_validator("changed_since")
    @classmethod
    def _recent(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return v
        if v.tzinfo is None:
            v = v.replace(tzinfo=UTC)
        if v < datetime.now(UTC) - MAX_REINDEX_AGE:
            raise ValueError("changed_since must be within the last 48 hours")
        return v

    @model_validator(mode="after")
    def _one_of(self) -> ReindexDocuments:
        if not self.document_ids and self.changed_since is None:
            raise ValueError("give document_ids or changed_since")
        return self


MODELS: dict[ActionName, type[_Params]] = {
    ActionName.rollback_deploy: RollbackDeploy,
    ActionName.revert_config: RevertConfig,
    ActionName.restart_service: RestartService,
    ActionName.toggle_flag: ToggleFlag,
    ActionName.switch_llm_fallback: SwitchLlmFallback,
    ActionName.flush_cache: FlushCache,
    ActionName.pause_ingestion: PauseIngestion,
    ActionName.quarantine_document: QuarantineDocument,
    ActionName.reindex_documents: ReindexDocuments,
}


def action_name(action: str) -> ActionName | None:
    try:
        return ActionName(action)
    except ValueError:
        return None


def parse(action: ActionName, params: dict[str, Any]) -> _Params:
    """Raises `ValueError` with a short reason when the params are invalid."""
    try:
        return MODELS[action].model_validate(params)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ())) or "params"
        raise ValueError(f"{where}: {first.get('msg', 'invalid')}") from None
