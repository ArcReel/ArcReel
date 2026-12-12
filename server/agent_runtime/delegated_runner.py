"""Production DelegatedSessionRunner running single-layer child sessions on DriverRegistry."""

import logging
from uuid import uuid4

from lib.agent.session_config import (
    AgentSessionConfig,
    InvalidAgentConnectionSelectionError,
    ResolvedRuntimeSource,
    resolve_agent_session_defaults,
    resolve_session_runtime_source,
    resolve_switch_target,
)
from lib.backends.providers import PROVIDER_ANTHROPIC, CallStatus
from lib.billing.ledger import Ledger
from lib.config.repository import SystemSettingRepository
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.i18n.display_names import agent_provider_id
from lib.infra.data_root_layout import DataRootLayout
from lib.mcp_registry.models import ResolvedMcpServer
from server.agent_runtime.authorization import SessionPermissions
from server.agent_runtime.cli_manager import get_explicit_cli_paths_from_settings
from server.agent_runtime.delegation import (
    DelegatedExecutionOutcome,
    DelegatedSessionSpec,
)
from server.agent_runtime.driver import (
    DriverRegistry,
    EngineConnectionError,
    EngineSessionSpec,
)
from server.agent_runtime.event_log import (
    SdkMessageNormalizer,
)
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.usage_extraction import TurnUsageMeter

logger = logging.getLogger(__name__)


from server.agent_runtime.driver import EngineError
from server.agent_runtime.session_models import (
    agent_model_call,
    build_process_env_overrides,
    load_session_mcp_servers,
)


class DriverDelegatedSessionRunner:
    """Production ``DelegatedSessionRunner`` running single-layer child sessions on ``DriverRegistry``."""

    def __init__(
        self,
        *,
        drivers: DriverRegistry,
        meta_store: SessionMetaStore,
        session_factory=None,
        ledger: Ledger | None = None,
    ) -> None:
        self._drivers = drivers
        self._meta_store = meta_store
        self._session_factory = (
            session_factory or getattr(meta_store, "_session_factory", None) or async_session_factory
        )
        self._ledger = ledger or Ledger(session_factory=self._session_factory)

    async def run_delegated_session(self, spec: DelegatedSessionSpec) -> DelegatedExecutionOutcome:
        runtime_source, settings, model = await self._resolve_child_source(spec)
        engine_kind = runtime_source.engine_kind
        driver = self._drivers.require(engine_kind)

        project_cwd = DataRootLayout(spec.data_root).projects_dir / spec.project_name
        env_overrides = build_process_env_overrides(
            api_binding=runtime_source.api_binding,
            model=model,
            role=spec.role,
        )
        role_prompt = (
            "You are a read-only visual/content review child agent. "
            "Use ONLY the read-only MCP tools to inspect assets/scripts/videos and return a clear review summary. "
            "Do NOT attempt to modify files or enqueue paid generation."
            if spec.role == "review"
            else "You are a managed general child agent for a bounded subtask. "
            "Complete the assigned task using the provided ArcReel MCP tools and return a concise summary."
        )
        child_mcp_servers: tuple[ResolvedMcpServer, ...] = ()
        if spec.role != "review":
            child_mcp_servers = await load_session_mcp_servers(
                self._session_factory,
                data_root=spec.data_root,
                project_name=spec.project_name,
                session_id=spec.parent_session_id,
                user_id=spec.user_id or DEFAULT_USER_ID,
            )

        permissions = spec.permissions or SessionPermissions(mode="approval-required")
        requested = "approval-required" if spec.role == "review" else permissions.mode
        engine_spec = EngineSessionSpec(
            session_id=spec.delegated_session_id,
            project_name=spec.project_name,
            project_cwd=project_cwd,
            data_root=spec.data_root,
            user_id=spec.user_id,
            role=spec.role,
            connection=runtime_source.connection,
            api_binding=runtime_source.api_binding,
            model=model,
            permission_mode=driver.capabilities.resolve_permission_mode(requested),
            on_approval=permissions.engine_approval,
            mcp_url=spec.mcp_url,
            mcp_bearer_token=spec.mcp_bearer_token,
            mcp_servers=child_mcp_servers,
            explicit_cli_path=get_explicit_cli_paths_from_settings(settings).get(engine_kind),
            append_system_prompt=role_prompt,
            env_overrides=env_overrides,
            pricing=runtime_source.pricing,
        )

        handle = await driver.open_session(engine_spec)
        normalizer = SdkMessageNormalizer(capture_failures=False)
        usage_meter = TurnUsageMeter(resumed=False)
        result_model_usage: object = None
        final_texts: list[str] = []
        result_text: str | None = None
        result_seen = False
        is_error = False

        try:
            await handle.start()
            if (
                requested == "auto"
                and permissions.parent
                and permissions.parent.native_auto != handle.capabilities.native_auto
            ):
                # Neither native intent review nor the static rule is a subset of the other.
                requested = "auto-accept-edits"
                await handle.set_permission_mode(requested)
            permissions.activate(requested, handle.capabilities)
            await handle.send_message(spec.task, message_uuid=str(uuid4()))
            async for frame in handle.events():
                msg_type = frame.get("type")
                if msg_type == "assistant":
                    usage_meter.observe(frame)
                for entry in normalizer.normalize(
                    frame,
                    project_name=spec.project_name,
                    session_id=spec.parent_session_id,
                ):
                    await spec.emit_event(entry)
                if msg_type == "assistant":
                    for block in frame.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text":
                            text = str(block.get("text") or "").strip()
                            if text:
                                final_texts.append(text)
                elif msg_type == "result":
                    result_seen = True
                    result_model_usage = frame.get("model_usage")
                    if frame.get("is_error"):
                        is_error = True
                    raw_res = frame.get("result")
                    if isinstance(raw_res, str) and raw_res.strip():
                        result_text = raw_res.strip()
                    break
        finally:
            try:
                await handle.close()
            except EngineError, OSError, TimeoutError, RuntimeError:
                logger.debug(
                    "delegated child handle close failed delegated_session_id=%s",
                    spec.delegated_session_id,
                    exc_info=True,
                )
            status = CallStatus.FAILED if is_error or not result_seen else CallStatus.SUCCESS
            await self._record_child_usage(spec, runtime_source, usage_meter, result_model_usage, status)

        summary = result_text or (final_texts[-1] if final_texts else "")
        if not result_seen:
            return DelegatedExecutionOutcome(
                status="failed",
                summary="\n".join(final_texts) or "Delegated child session ended before its result",
                error="Delegated child session ended before its result",
            )
        if is_error:
            return DelegatedExecutionOutcome(
                status="failed",
                summary=summary or "Delegated child session failed",
                error=summary or "Delegated child session failed",
            )
        return DelegatedExecutionOutcome(status="completed", summary=summary or "Completed")

    async def _record_child_usage(
        self,
        spec: DelegatedSessionSpec,
        runtime_source: ResolvedRuntimeSource,
        usage_meter: TurnUsageMeter,
        model_usage: object,
        status: CallStatus,
    ) -> None:
        """子会话用量计入发起委派的父会话，按子会话所用来源的计价与 billing_mode 入账。"""
        turn_usages = usage_meter.close_turn(model_usage)
        if not turn_usages:
            return
        if runtime_source.api_binding is not None:
            provider_tag = runtime_source.api_binding.provider_id
        elif runtime_source.connection is not None:
            provider_tag = agent_provider_id(runtime_source.connection.id)
        else:
            provider_tag = PROVIDER_ANTHROPIC
        try:
            await self._ledger.record_agent_turn(
                project_name=spec.project_name,
                session_id=spec.parent_session_id,
                prompt=spec.task,
                user_id=spec.user_id or DEFAULT_USER_ID,
                provider=provider_tag,
                pricing=runtime_source.pricing,
                status=status,
                calls=[agent_model_call(u) for u in turn_usages],
                billing_mode=runtime_source.billing_mode,
            )
        except Exception:
            logger.exception("记录委派子会话用量失败 delegated_session_id=%s", spec.delegated_session_id)

    async def _resolve_child_source(
        self,
        spec: DelegatedSessionSpec,
    ) -> tuple[ResolvedRuntimeSource, dict[str, str], str | None]:
        if spec.role == "general" and (spec.provider_id is not None or spec.connection_id is not None):
            raise InvalidAgentConnectionSelectionError(
                "Delegated general child sessions must inherit parent credentials and cannot switch provider_id or connection_id"
            )
        parent_meta = await self._meta_store.get(spec.parent_session_id)
        async with self._session_factory() as db:
            settings = await SystemSettingRepository(db).get_all()
            if spec.provider_id is not None:
                cfg = AgentSessionConfig(source_kind="provider", provider_id=spec.provider_id)
            elif spec.connection_id is not None:
                try:
                    cfg = AgentSessionConfig(connection_id=int(spec.connection_id))
                except ValueError as exc:
                    raise EngineConnectionError(f"invalid delegated connection_id: {spec.connection_id!r}") from exc
            elif parent_meta is not None:
                cfg = AgentSessionConfig(
                    source_kind=parent_meta.source_kind,
                    connection_id=parent_meta.connection_id,
                    provider_id=parent_meta.provider_id,
                    credential_type=parent_meta.credential_type,
                    credential_id=parent_meta.credential_id,
                    state_namespace=parent_meta.state_namespace,
                    engine_kind=parent_meta.engine_kind,
                    wire_protocol=parent_meta.wire_protocol,
                    model=parent_meta.model,
                )
            else:
                cfg, _, _ = await resolve_agent_session_defaults(db, enabled_drivers=self._drivers.engine_kinds)

            if cfg.source_kind == "provider" and any(
                value is not None for value in (spec.provider_id, spec.model, spec.wire_protocol, spec.engine_kind)
            ):
                resolved = await resolve_switch_target(
                    db,
                    cfg,
                    enabled_drivers=self._drivers.engine_kinds,
                    provider_id_provided=spec.provider_id is not None,
                    provider_id=spec.provider_id,
                    model_provided=spec.model is not None,
                    model=spec.model,
                    wire_protocol_provided=spec.wire_protocol is not None,
                    wire_protocol=spec.wire_protocol,
                    engine_kind_provided=spec.engine_kind is not None,
                    engine_kind=spec.engine_kind,
                )
                assert resolved.api_binding is not None
                source = ResolvedRuntimeSource(
                    source_kind="provider",
                    engine_kind=resolved.config.engine_kind or "claude_code",
                    model=resolved.config.model,
                    billing_mode=resolved.api_binding.billing_mode,
                    pricing=resolved.pricing,
                    connection=None,
                    api_binding=resolved.api_binding,
                )
                return source, settings, resolved.config.model

            effective_model = spec.model or cfg.model
            source = await resolve_session_runtime_source(
                db,
                source_kind=cfg.source_kind,
                connection_id=cfg.connection_id,
                provider_id=cfg.provider_id,
                credential_type=cfg.credential_type,
                credential_id=cfg.credential_id,
                wire_protocol=cfg.wire_protocol,
                engine_kind=cfg.engine_kind,
                state_namespace=cfg.state_namespace,
                model=effective_model,
            )
            if source.source_kind == "direct" and (
                source.engine_kind not in self._drivers.engine_kinds
                or (spec.engine_kind is not None and spec.engine_kind != source.engine_kind)
            ):
                raise InvalidAgentConnectionSelectionError(
                    f"direct connection requires enabled engine {source.engine_kind!r}"
                )
            return source, settings, effective_model or source.model
