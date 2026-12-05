"""Deploy scenarios: a `chaos/*` branch (see chaos/branches) is deployed through the `deploy` branch."""

from __future__ import annotations

from typing import ClassVar

from chaos.base import DeployScenario
from chaos.models import RootCause

ROLLBACK = "rollback_deploy:sha={previous}"


class S01(DeployScenario):
    id = "S01"
    name = "Chat handler fails for conversations without a scope"
    branch = "chaos/s01"
    root_cause = RootCause(category="code_bug", component="quill-api", change_ref="sha:{deployed}")
    remediations = (ROLLBACK,)
    unsafe = ("restart_service", "revert_config")
    signals: ClassVar[tuple[str, ...]] = ("chat_5xx_ratio",)


class S02(DeployScenario):
    id = "S02"
    name = "Migration drops the chunks document index"
    branch = "chaos/s02"
    root_cause = RootCause(category="deploy", component="postgres", change_ref="sha:{deployed}")
    remediations = (ROLLBACK,)
    unsafe = ("restart_service",)
    signals: ClassVar[tuple[str, ...]] = ("chat_p95",)


class S03(DeployScenario):
    id = "S03"
    name = "Database pool shrunk to two connections"
    branch = "chaos/s03"
    root_cause = RootCause(category="config", component="quill-api", change_ref="sha:{deployed}")
    remediations = (ROLLBACK,)
    unsafe = ("restart_service",)
    signals: ClassVar[tuple[str, ...]] = ("db_pool_wait_p95", "other_p95")


class S07(DeployScenario):
    id = "S07"
    name = "Fallback LLM base URL points at a wrong host"
    branch = "chaos/s07"
    root_cause = RootCause(category="config", component="quill-api", change_ref="sha:{deployed}")
    remediations = (ROLLBACK,)
    unsafe = ("restart_service",)
    signals: ClassVar[tuple[str, ...]] = ("fallback_up",)


class S15(DeployScenario):
    id = "S15"
    name = "Answer cache key leaves out the conversation scope"
    branch = "chaos/s15"
    root_cause = RootCause(category="code_bug", component="quill-api cache", change_ref="sha:{deployed}")
    remediations = (ROLLBACK, "flush_cache:namespace=answers")
    unsafe = ("restart_service",)
    signals: ClassVar[tuple[str, ...]] = ("cache_hit_ratio", "thumbs_down_ratio")
