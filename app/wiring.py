"""Composition root: builds every module's objects once and connects them (spec section 16).

Only this module and `app/main.py` may import both the executor and the modules that must not
see it (agents, MCP servers, Slack); they receive what they need as plain interfaces.
"""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common import migrate
from app.common.auth.service_tokens import ServiceTokens, ServiceTokenSettings
from app.common.auth.sessions import SessionCodec
from app.common.db import database_url, make_engine, psycopg_conninfo
from app.common.grafana import Annotator, GrafanaSettings
from app.common.jobs import Job, JobQueue
from app.common.llm import LLMClient, PostgresBudgetStore, PriceTable
from app.common.logging import get_logger
from app.common.settings import DatabaseSettings, LLMSettings, ServiceSettings
from app.common.tasks import TaskSpec
from app.loadgen.settings import LoadgenSettings
from app.loadgen.task import Loadgen
from app.mcp.session import McpFactory
from app.mcp.telemetry.clients.grafana import Prometheus
from app.quill.admin import QuillAdmin
from app.quill.context import QuillContext
from app.quill.faults import llm_fault_hook
from app.quill.rag.cache import AnswerCache
from app.quill.settings import QuillSettings
from app.quill_ops.interface import QuillOps
from app.quill_ops.store import OpsStore
from app.triage import approvals as approvals_mod
from app.triage import worker
from app.triage.agents import prompts as agent_prompts
from app.triage.agents.service import GraphInvestigator
from app.triage.api import routes as triage_routes
from app.triage.api.alerts.intake import INVESTIGATE, AlertIntake
from app.triage.api.alerts.poller import AlertPoller
from app.triage.approvals import RESUME, Approvals
from app.triage.context import TriageContext
from app.triage.detector.service import Detector
from app.triage.events import Broadcaster, StepEmitter
from app.triage.executor.actions.perform import Actions
from app.triage.executor.executor import Executor
from app.triage.executor.render import RenderClient
from app.triage.executor.settings import ExecutorSettings
from app.triage.knowledge.indexer import index_static, write_incident_memory
from app.triage.knowledge.reranker import Reranker
from app.triage.knowledge.retriever import Knowledge
from app.triage.settings import TriageSettings
from app.triage.slack_bot.bot import SlackBot
from app.triage.slack_bot.bot import http_router as slack_http_router

log = get_logger(__name__)

UNCONFIGURED_URL = "postgresql+asyncpg://unconfigured@localhost:1/unconfigured"


def secret(value: Any) -> str | None:
    return value.get_secret_value() if value is not None else None


def session_codec(app: str, secret: Any, service: ServiceSettings) -> SessionCodec:
    value = secret.get_secret_value() if secret is not None else None
    if not value or len(value) < 32:
        if service.env == "prod":
            log.error("session_secret_missing", app=app)
        value = secrets.token_urlsafe(48)  # sessions do not survive a restart
    return SessionCodec(app, value, secure=service.public_url.startswith("https://"))


@dataclass
class Services:
    service: ServiceSettings
    engine: AsyncEngine
    db_configured: bool
    llm_settings: LLMSettings
    llm: LLMClient
    annotator: Annotator
    ops: OpsStore
    quill_ops: QuillOps
    tokens: ServiceTokens
    jobs: JobQueue
    quill: QuillContext
    executor_settings: ExecutorSettings
    triage: TriageContext | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class LazyInvestigator:
    """The job handlers exist before startup; the graph investigator needs the async checkpointer."""

    def __init__(self) -> None:
        self.target: worker.Investigator | None = None

    def _get(self) -> worker.Investigator:
        if self.target is None:
            raise RuntimeError("the investigator is not ready (checkpointer not opened yet)")
        return self.target

    async def investigate(self, incident_id: str) -> None:
        await self._get().investigate(incident_id)

    async def resume(self, incident_id: str, payload: dict[str, Any]) -> None:
        await self._get().resume(incident_id, payload)


def build_services(
    service: ServiceSettings, *, engine: AsyncEngine | None = None, llm: LLMClient | None = None
) -> Services:
    db = DatabaseSettings()
    configured = engine is not None or db.database_url is not None
    if engine is None:
        engine = make_engine(database_url(db)) if db.database_url else make_engine(make_url(UNCONFIGURED_URL))
    llm_settings = LLMSettings()
    annotator = Annotator(GrafanaSettings())
    ops = OpsStore(engine, annotator)
    if llm is None:
        llm = LLMClient(llm_settings, PostgresBudgetStore(engine), PriceTable.load())
    llm.fault_hook = llm_fault_hook(ops)
    executor_settings = ExecutorSettings()
    tokens = ServiceTokens.from_settings(
        ServiceTokenSettings(),
        ops_write_sha256=executor_settings.write_token_sha256(),
        quill_admin_sha256=executor_settings.admin_token_sha256(),
    )
    quill_settings = QuillSettings()
    jobs = JobQueue(engine)
    quill = QuillContext(
        engine=engine,
        llm=llm,
        ops=ops,
        cache=AnswerCache(engine),
        jobs=jobs,
        codec=session_codec("quill", quill_settings.session_secret_quill, service),
        settings=quill_settings,
        service=service,
    )
    services = Services(
        service=service,
        engine=engine,
        db_configured=configured,
        llm_settings=llm_settings,
        llm=llm,
        annotator=annotator,
        ops=ops,
        quill_ops=QuillOps(ops, tokens),
        tokens=tokens,
        jobs=jobs,
        quill=quill,
        executor_settings=executor_settings,
    )
    services.extra["executor"] = build_executor(services, db if configured else None)
    if configured and LoadgenSettings().loadgen_enabled:
        loadgen = Loadgen(
            engine,
            quill.codec,
            base_url=service.public_url,
            account=quill_settings.quill_demo_account,
            per_hour=llm_settings.loadgen_questions_per_hour,
        )
        if loadgen.configured:
            services.extra.setdefault("tasks", []).append(TaskSpec("loadgen", loadgen.run))
    build_triage(services, db if configured else None)
    return services


def build_executor(services: Services, db: DatabaseSettings | None) -> Executor:
    """The executor and its write credentials; handed to the graph only as `ExecutorPort`."""
    es = services.executor_settings
    write = es.quill_ops_write_token.get_secret_value() if es.quill_ops_write_token else None
    admin = es.quill_admin_token.get_secret_value() if es.quill_admin_token else None
    render = (
        RenderClient(es.render_api_key.get_secret_value(), es.render_service_id)
        if es.render_api_key and es.render_service_id
        else None
    )
    url = database_url(db) if db is not None else None
    quill_admin = QuillAdmin(services.quill, services.tokens)
    actions = Actions(
        engine=services.engine,
        quill_ops=services.quill_ops,
        write_token=write,
        quill_admin=quill_admin,
        admin_token=admin,
        render=render,
        current_revision=partial(migrate.current_revision, url) if url is not None else None,
        downgrade=partial(migrate.downgrade_to, url) if url is not None else None,
    )
    return Executor(
        engine=services.engine,
        actions=actions,
        quill_ops=services.quill_ops,
        write_token=write,
        quill_admin=quill_admin,
        admin_token=admin,
        annotator=services.annotator,
        actions_enabled=es.triage_actions_enabled,
        dry_run=es.executor_dry_run,
        env=services.service.env,
    )


def build_triage(services: Services, db: DatabaseSettings | None) -> TriageContext:
    """Triage API, alert poller, investigation jobs and the agent graph."""
    settings = TriageSettings()
    service = services.service
    emitter = StepEmitter(services.engine, Broadcaster())
    intake = AlertIntake(
        services.engine,
        emitter,
        triage_version=service.deploy_sha,
        agent_mode=settings.agent_mode,
        prompt_versions=agent_prompts.versions(),
    )
    ctx = TriageContext(
        engine=services.engine,
        emitter=emitter,
        intake=intake,
        approvals=Approvals(services.engine, emitter, env=service.env),
        codec=session_codec("triage", settings.session_secret_triage, service),
        tokens=services.tokens,
        settings=settings,
        service=service,
    )
    read_token = ServiceTokenSettings().quill_ops_read_token
    mcp = McpFactory.from_env(
        services.engine, services.quill_ops, read_token.get_secret_value() if read_token else None
    )
    mcp.record = settings.eval_record
    ctx.integrations = partial(integration_status, settings, mcp)
    investigator = LazyInvestigator()
    poller = AlertPoller(
        intake,
        settings.grafana_api_url,
        settings.grafana_alerts_token.get_secret_value() if settings.grafana_alerts_token else None,
    )

    slack = SlackBot(
        services.engine,
        ctx.approvals,
        bot_token=secret(settings.slack_bot_token),
        app_token=secret(settings.slack_app_token),
        signing_secret=secret(settings.slack_signing_secret),
        channel=settings.slack_incidents_channel,
        public_url=service.public_url,
    )
    if slack.configured:
        services.extra["notifier"] = slack
        emitter.listeners.append(slack.on_step)
    services.extra["slack"] = slack

    knowledge = Knowledge(
        services.engine,
        services.llm,
        Reranker(
            services.llm_settings.llm_model_rerank,
            key.get_secret_value() if (key := services.llm_settings.nvidia_api_key) else None,
        ),
    )
    services.extra["knowledge"] = knowledge
    ctx.extra["memory_writer"] = partial(write_incident_memory, services.engine, services.llm)
    if settings.chaos_runner_url:
        ctx.extra["chaos_runner_url"] = settings.chaos_runner_url
        ctx.extra["chaos_runner_token"] = secret(settings.chaos_runner_token)

    async def index_knowledge() -> None:
        if db is None or services.llm_settings.nvidia_api_key is None:
            return

        async def run() -> None:
            try:
                await index_static(services.engine, services.llm)
            except Exception as exc:  # retrieval keeps working with the previous index
                log.warning("knowledge_index_failed", error_type=type(exc).__name__)

        services.extra["knowledge_index_task"] = asyncio.create_task(run())

    async def open_investigator() -> None:
        if db is None:
            return
        from app.triage.agents.checkpoint import open_checkpointer

        saver, pool = await open_checkpointer(psycopg_conninfo(db))
        services.extra["checkpoint_pool"] = pool
        investigator.target = GraphInvestigator(
            engine=services.engine,
            llm=services.llm,
            emitter=emitter,
            settings=settings,
            checkpointer=saver,
            mcp=mcp,
            executor=services.extra.get("executor"),
            knowledge=services.extra.get("knowledge"),
            notifier=services.extra.get("notifier"),
        )

    async def on_investigate(job: Job) -> None:
        await worker.handle_investigate(services.engine, investigator, emitter, job)

    async def on_resume(job: Job) -> None:
        await worker.handle_resume(services.engine, investigator, job)

    services.triage = ctx
    services.extra.setdefault("routers", []).append(triage_routes.make_router(ctx))
    services.extra.setdefault("job_handlers", {}).update({INVESTIGATE: on_investigate, RESUME: on_resume})
    services.extra.setdefault("startup_hooks", []).extend([open_investigator, index_knowledge])
    tasks: list[TaskSpec] = services.extra.setdefault("tasks", [])
    tasks.append(TaskSpec("proposal_expiry", partial(approvals_mod.run_expiry, services.engine, emitter)))
    if poller.configured:
        tasks.append(TaskSpec("alert_poller", poller.run))
    src = mcp.sources
    if src.grafana_prom_url and src.grafana_read_token:
        detector = Detector(services.engine, Prometheus(src), intake)
        services.extra["detector"] = detector
        tasks.append(TaskSpec("detector", detector.run))
    if slack.configured:
        tasks.append(TaskSpec("slack", slack.run_updates))
    if slack.socket_mode:
        tasks.append(TaskSpec("slack_socket", slack.run_socket))
    if slack.http_mode:
        services.extra["routers"].append(slack_http_router(slack))
    services.extra["investigator"] = investigator
    services.extra["mcp"] = mcp
    return ctx


async def integration_status(settings: TriageSettings, mcp: McpFactory) -> dict[str, Any]:
    """Which integrations are configured (the Settings page); no secrets, no network calls."""
    src = mcp.sources
    return {
        "grafana_alerts": bool(settings.grafana_api_url and settings.grafana_alerts_token),
        "prometheus": bool(src.grafana_prom_url and src.grafana_read_token),
        "loki": bool(src.grafana_loki_url and src.grafana_read_token),
        "tempo": bool(src.grafana_tempo_url and src.grafana_read_token),
        "github": mcp.github.configured,
        "slack": bool(settings.slack_bot_token and settings.slack_app_token),
        "agent_mode": settings.agent_mode,
        "knowledge_enabled": settings.knowledge_enabled,
        "validator_enabled": settings.validator_enabled,
        "summarise_enabled": src.summarise_enabled,
    }
