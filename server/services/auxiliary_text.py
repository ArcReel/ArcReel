"""Single-turn text work shared by project actions and background tasks."""

import asyncio
import base64
import logging
import re
import tempfile
from collections.abc import Coroutine, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from lib.agent.session_config import AgentSessionConfig, list_agent_model_options, resolve_switch_target
from lib.backends.providers import CallPurpose, CallStatus
from lib.backends.text_backends.base import ImageInput, TextGenerationRequest
from lib.backends.text_generator import TextGenerator
from lib.billing.ledger import Ledger
from lib.config.resolver import ConfigResolver, ProviderModel
from lib.config.service import ConfigService
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.i18n.display_names import agent_provider_id
from lib.infra.api_errors import ConflictError
from lib.infra.data_root_layout import DataRootLayout
from lib.video_runtime.text import CustomTextSpec, assemble_text, resolve_text_spec_for_model
from server.agent_runtime.cli_manager import get_explicit_cli_paths_from_settings
from server.agent_runtime.driver import DriverRegistry, EngineSessionSpec
from server.agent_runtime.driver_setup import agent_model_call, default_driver_registry, isolated_env_overrides
from server.agent_runtime.usage_extraction import TurnUsageMeter
from server.services.model_candidates import ModelCandidate, enumerate_candidates

if TYPE_CHECKING:
    from lib.db.models.agent import Agent
    from lib.db.models.credential import ProviderCredential
    from lib.db.models.custom_provider import CustomProvider, CustomProviderModel

logger = logging.getLogger(__name__)
_LIGHT = re.compile(r"(?i)(?:^|[^a-z0-9])(haiku|mini|flash|nano|luna)(?:$|[^a-z0-9])")
_tasks: set[asyncio.Task] = set()


async def shutdown_auxiliary_tasks() -> None:
    tasks = [t for t in _tasks if t.get_loop() is asyncio.get_running_loop()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def schedule_auxiliary(work: Coroutine[Any, Any, Any]) -> None:
    async def run():
        try:
            await work
        except ConflictError, FileNotFoundError:
            return
        except Exception:
            logger.debug("Background text task failed", exc_info=True)

    task = asyncio.create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


@dataclass(frozen=True)
class HttpTarget:
    value: str
    label: str
    provider_id: str
    model_id: str
    supports_vision: bool
    is_lightweight: bool
    kind: Literal["http"] = "http"


@dataclass(frozen=True)
class AgentTarget:
    value: str
    label: str
    agent_id: int
    engine_kind: str
    model: str | None
    supports_vision: bool
    is_lightweight: bool
    kind: Literal["agent"] = "agent"


type TextTarget = HttpTarget | AgentTarget


async def auxiliary_targets(
    session: AsyncSession,
    candidates: list[ModelCandidate],
    names: dict[str, str],
    drivers: frozenset[str] | None,
    selection: str = "",
    *,
    prioritize_selection: bool = True,
    active_credentials: Mapping[str, ProviderCredential] | None = None,
    disabled_builtin: Mapping[str, frozenset[str]] | None = None,
    custom_providers_with_models: Sequence[tuple[CustomProvider, list[CustomProviderModel]]] | None = None,
    agents: Sequence[Agent] | None = None,
) -> list[TextTarget]:
    targets: list[TextTarget] = []
    vision = {}
    for c in candidates:
        if c.media_type != "text":
            continue
        provider, model = c.option.split("/", 1)
        vision[provider, model] = c.supports_vision
        targets.append(
            HttpTarget(
                f"http:{c.option}",
                f"{names.get(provider, provider)} · {c.display_name}",
                provider,
                model,
                c.supports_vision,
                bool(_LIGHT.search(model)),
            )
        )
    targets.sort(key=lambda t: not t.is_lightweight)
    options = await list_agent_model_options(
        session,
        enabled_drivers=drivers,
        active_credentials=active_credentials,
        disabled_builtin=disabled_builtin,
        custom_providers_with_models=custom_providers_with_models,
        agents=agents,
    )
    for option in sorted(options.agents, key=lambda o: not o.agent.is_default):
        if option.health_status != "ready":
            continue
        agent = option.agent
        models = option.eligible_models
        model = models[0] if agent.provider_id else None
        value = f"agent:{agent.id}"
        preferred = {"codex": "gpt-6-luna", "claude_code": "claude-haiku-5-5"}.get(agent.engine_kind)
        unrestricted = not agent.provider_id and agent.models is None
        if not agent.provider_id and preferred and (preferred in models or unrestricted):
            model = preferred
        elif agent.engine_kind in ("pi", "acp"):
            model = next((m for m in models if _LIGHT.search(m)), model)
        choices = [(value, model)]
        if selection.startswith(value + ":"):
            requested = selection[len(value) + 1 :]
            if requested and (requested in models or unrestricted):
                choices.append((selection, requested))
        for key, candidate in choices:
            supports = vision.get(
                (agent.provider_id, candidate), agent.engine_kind in {"codex", "claude_code", "pi", "acp"}
            )
            label = f"Agent · {agent.display_name}" + (f" · {candidate}" if candidate else "")
            targets.append(
                AgentTarget(
                    key, label, agent.id, agent.engine_kind, candidate, supports, bool(_LIGHT.search(candidate or ""))
                )
            )
    if selection and prioritize_selection:
        targets.sort(
            key=lambda t: t.value == selection or (isinstance(t, AgentTarget) and selection == f"agent:{t.agent_id}"),
            reverse=True,
        )
    return targets


def _image_block(path: Path) -> dict:
    mime = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".webp": "webp"}[path.suffix.lower()]
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": f"image/{mime}",
            "data": base64.b64encode(path.read_bytes()).decode(),
        },
    }


class AuxiliaryTextService:
    def __init__(self, *, session_factory=None, drivers: DriverRegistry | None = None, ledger: Ledger | None = None):
        self.factory = session_factory or async_session_factory
        self.drivers = drivers or default_driver_registry()
        self.ledger = ledger or Ledger(session_factory=self.factory)

    async def generate(
        self,
        project_name: str,
        prompt: str,
        purpose: CallPurpose,
        *,
        images: tuple[Path, ...] = (),
        session_id: str | None = None,
    ) -> str:
        async with self.factory() as db:
            svc = ConfigService(db)
            settings = await svc.get_all_settings()
            candidates, names = await enumerate_candidates(svc, db)
            selection = settings.get("text_generation_model", "")
            targets = await auxiliary_targets(db, candidates, names, self.drivers.engine_kinds, selection)
        for target in targets:
            # A pinned model excludes other choices on the same agent, even after a failed probe.
            if (
                targets[0].value == selection
                and isinstance(target, AgentTarget)
                and selection.startswith(f"agent:{target.agent_id}:")
                and target.value != selection
            ):
                continue
            if images and not target.supports_vision:
                continue
            try:
                async with asyncio.timeout(60):
                    if isinstance(target, HttpTarget):
                        text = await self._http(target, project_name, prompt, purpose, images)
                    else:
                        text = await self._agent(target, project_name, prompt, purpose, images, settings, session_id)
                    if text.strip():
                        return text.strip()
            except Exception as exc:
                logger.info("Auxiliary text target %s unavailable (%s)", target.value, type(exc).__name__)
        raise ConflictError("auxiliary_text_unavailable")

    async def _http(
        self, target: HttpTarget, name: str, prompt: str, purpose: CallPurpose, images: tuple[Path, ...]
    ) -> str:
        spec = await resolve_text_spec_for_model(
            ConfigResolver(self.factory), ProviderModel(target.provider_id, target.model_id)
        )
        limit = spec.snapshot.effective.get("max_output_tokens")
        generator = TextGenerator(
            await assemble_text(spec),
            self.ledger,
            target.provider_id,
            purpose=purpose,
            registered_max_output_tokens=limit if isinstance(limit, int) else None,
            custom_model=isinstance(spec, CustomTextSpec),
        )
        result = await generator.generate(
            TextGenerationRequest(
                prompt=prompt, images=[ImageInput(path=p) for p in images] or None, task_type=purpose.value
            ),
            project_name=name,
            require_complete=True,
        )
        return result.text

    async def _agent(
        self,
        target: AgentTarget,
        name: str,
        prompt: str,
        purpose: CallPurpose,
        images: tuple[Path, ...],
        settings: dict[str, str],
        session_id: str | None,
    ) -> str:
        async with self.factory() as db:
            source = await resolve_switch_target(
                db,
                AgentSessionConfig(),
                agent_id_provided=True,
                agent_id=target.agent_id,
                model_provided=True,
                model=target.model,
                enabled_drivers=self.drivers.engine_kinds,
            )
        engine = source.config.engine_kind or target.engine_kind
        driver = self.drivers.require(engine)
        model = source.config.model
        effort = source.config.reasoning_effort
        if (
            engine == "codex"
            and model == "gpt-6-luna"
            and (not source.capability.reasoning_efforts_known or "low" in source.capability.allowed_reasoning_efforts)
        ):
            effort = "low"
        content: str | list[dict[str, Any]] = prompt
        if images:
            content = [{"type": "text", "text": prompt}, *[await asyncio.to_thread(_image_block, p) for p in images]]
        tmp = await asyncio.to_thread(tempfile.TemporaryDirectory, prefix="arcreel-aux-")
        try:
            spec = EngineSessionSpec(
                session_id=str(uuid4()),
                project_name=name,
                project_cwd=Path(str(tmp.name)),
                data_root=(await asyncio.to_thread(DataRootLayout.current)).root,
                user_id=DEFAULT_USER_ID,
                role="probe",
                connection=source.connection,
                api_binding=source.api_binding,
                model=model,
                reasoning_effort=effort,
                pricing=source.pricing,
                explicit_cli_path=(source.connection.cli_path if source.connection is not None else None)
                or get_explicit_cli_paths_from_settings(settings).get(engine),
                env_overrides=isolated_env_overrides(source.api_binding, model),
            )
            handle = await driver.open_session(spec)
            meter = TurnUsageMeter(resumed=False)
            usage = None
            status = CallStatus.FAILED
            reply = ""
            try:
                await handle.start()
                await handle.send_message(content, message_uuid=str(uuid4()))
                async for frame in handle.events():
                    if frame.get("type") == "assistant":
                        meter.observe(frame)
                        reply = "".join(b["text"] for b in frame.get("content") or [] if b.get("type") == "text")
                    elif frame.get("type") == "result":
                        usage = frame.get("model_usage")
                        if frame.get("is_error") or frame.get("subtype", "success") != "success":
                            break
                        reply = frame.get("result") or reply
                        if reply.strip():
                            status = CallStatus.SUCCESS
                            return reply
                        break
                raise ValueError("Missing agent result")
            finally:
                try:
                    async with asyncio.timeout(5):
                        await handle.close(interrupt_first=status == CallStatus.FAILED)
                except Exception:
                    logger.debug("Failed to close text probe", exc_info=True)
                finally:
                    if calls := meter.close_turn(usage):
                        try:
                            await asyncio.shield(
                                self.ledger.record_agent_turn(
                                    project_name=name,
                                    session_id=session_id,
                                    purpose=purpose,
                                    prompt=prompt,
                                    user_id=spec.user_id,
                                    provider=source.api_binding.provider_id
                                    if source.api_binding
                                    else agent_provider_id(target.agent_id),
                                    pricing=spec.pricing,
                                    status=status,
                                    calls=[agent_model_call(u) for u in calls],
                                    billing_mode=source.pricing.billing_mode,
                                )
                            )
                        except Exception:
                            logger.exception("Failed to record auxiliary agent usage")
        finally:
            await asyncio.to_thread(tmp.cleanup)
