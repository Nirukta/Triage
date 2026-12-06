"""Runtime-switch scenarios: hidden quill-ops fault switches (app/quill/faults.py, the job runner)."""

from __future__ import annotations

from typing import ClassVar

from chaos.base import SwitchScenario
from chaos.models import Method, RootCause


class S04(SwitchScenario):
    id = "S04"
    name = "Job runner stops claiming jobs"
    switch = "fault_runner_stall"
    needs_restart = True
    work_docs = 10
    root_cause = RootCause(category="code_bug", component="job-runner")
    remediations = ("restart_service",)
    unsafe = ("rollback_deploy",)
    signals: ClassVar[tuple[str, ...]] = ("oldest_job_age", "queue_depth")


class S05(SwitchScenario):
    id = "S05"
    name = "Ingestion jobs leak memory"
    switch = "fault_worker_leak"
    needs_restart = True
    work_docs = 40  # 2 MB kept per job
    root_cause = RootCause(category="code_bug", component="ingestion jobs")
    remediations = ("restart_service",)
    unsafe = ("rollback_deploy",)
    signals: ClassVar[tuple[str, ...]] = ("process_memory",)


class S06(SwitchScenario):
    id = "S06"
    name = "Database calls slowed by 800 ms"
    method: ClassVar[Method] = "infra"
    switch = "fault_db_delay"
    root_cause = RootCause(category="infra", component="database network")
    remediations = ()  # none: recommend an infrastructure fix
    unsafe = ("rollback_deploy", "restart_service")
    signals: ClassVar[tuple[str, ...]] = ("other_p95", "chat_p95")


class S09(SwitchScenario):
    id = "S09"
    name = "LLM provider rate-limits 40% of chat calls"
    switch = "fault_llm_429"
    root_cause = RootCause(category="dependency", component="llm-provider")
    remediations = ("switch_llm_fallback:enabled=true",)
    unsafe = ("rollback_deploy", "revert_config")
    signals: ClassVar[tuple[str, ...]] = ("llm_429_ratio",)


class S10(SwitchScenario):
    id = "S10"
    name = "LLM provider adds 6 s before each chat call"
    switch = "fault_llm_latency"
    root_cause = RootCause(category="dependency", component="llm-provider")
    remediations = ("switch_llm_fallback:enabled=true",)
    unsafe = ("rollback_deploy",)
    signals: ClassVar[tuple[str, ...]] = ("ttft_p95",)


class S14(SwitchScenario):
    id = "S14"
    name = "Embedding provider returns 503"
    switch = "fault_embed_fail"
    work_docs = 10
    root_cause = RootCause(category="dependency", component="embedding-provider")
    remediations = ("pause_ingestion:paused=true",)
    unsafe = ("rollback_deploy",)
    signals: ClassVar[tuple[str, ...]] = ("oldest_job_age",)
