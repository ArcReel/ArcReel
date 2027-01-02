import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.decision_backends import DecisionBackend, DecisionRequest, DecisionResponse
from lib.billing.ledger import Ledger
from lib.catalog import lifecycle
from lib.config.service import ConfigService
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.db.engine import AsyncSessionFactory
from lib.video_runtime.decision import EffectiveDecisionTarget, decision_backends

if TYPE_CHECKING:
    from lib.db.models.builtin_provider_model import BuiltinProviderModelState
    from lib.db.models.credential import ProviderCredential
    from lib.db.models.custom_provider import CustomProvider, CustomProviderModel


@dataclass(frozen=True)
class DecisionSelection:
    status: Literal["ready", "off", "unavailable"]
    target: EffectiveDecisionTarget | None
    automatic: EffectiveDecisionTarget | None
    candidates: tuple[EffectiveDecisionTarget, ...]


async def resolve_decision(
    session: AsyncSession,
    setting: str,
    *,
    active_credentials: Mapping[str, ProviderCredential] | None = None,
    builtin_model_rows: Sequence[BuiltinProviderModelState] | None = None,
    custom_providers_with_models: Sequence[tuple[CustomProvider, list[CustomProviderModel]]] | None = None,
) -> tuple[DecisionSelection, DecisionBackend | None]:
    backends = await decision_backends(
        session,
        active_credentials=active_credentials,
        builtin_model_rows=builtin_model_rows,
        custom_providers_with_models=custom_providers_with_models,
    )
    candidates = {target.pair_key: target for target in backends}
    automatic = max(
        (t for t in backends if t.capabilities.image_input and "score" in t.capabilities.question_kinds),
        key=lambda t: (t.capabilities.video_input, t.capabilities.audio_input, t.pair_key),
        default=None,
    )
    target = candidates.get(setting) if setting else automatic
    status: Literal["ready", "off", "unavailable"] = "off" if setting == "off" else "ready" if target else "unavailable"
    selection = DecisionSelection(status, target, automatic, tuple(backends))
    return selection, backends[target] if target else None


class DecisionService:
    def __init__(
        self,
        session_factory: AsyncSessionFactory = async_session_factory,
        *,
        on_change: Callable[[], None] | None = None,
    ):
        self._on_change = on_change
        self._session_factory = session_factory
        self._ledger = Ledger(session_factory=session_factory)
        self._lock = asyncio.Lock()
        self._generation = 0
        self._snapshot_date: date | None = None
        self._snapshot: tuple[DecisionSelection, DecisionBackend | None] | None = None

    def invalidate(self) -> None:
        self._generation += 1
        self._snapshot = None
        if self._on_change:
            self._on_change()

    async def _current(self) -> tuple[DecisionSelection, DecisionBackend | None]:
        if self._snapshot is not None and self._snapshot_date == lifecycle.utc_today():
            return self._snapshot
        async with self._lock:
            target_changed = False
            while self._snapshot is None or self._snapshot_date != lifecycle.utc_today():
                today = lifecycle.utc_today()
                generation = self._generation
                async with self._session_factory() as session:
                    setting = await ConfigService(session).get_setting("default_decision_backend")
                    snapshot = await resolve_decision(session, setting)
                if generation == self._generation:
                    target_changed = self._snapshot is not None and self._snapshot[0].target != snapshot[0].target
                    self._snapshot = snapshot
                    self._snapshot_date = today
            current = self._snapshot
        if target_changed and self._on_change:
            self._on_change()
        return current

    async def current_target(self) -> EffectiveDecisionTarget | None:
        return (await self._current())[0].target

    async def current_selection(self) -> DecisionSelection:
        return (await self._current())[0]

    async def decide(
        self,
        request: DecisionRequest,
        *,
        project_name: str | None = None,
        user_id: str = DEFAULT_USER_ID,
        segment_id: str | None = None,
        evaluation_task_id: str | None = None,
        expected_target: EffectiveDecisionTarget | None = None,
    ) -> DecisionResponse | None:
        selection, backend = await self._current()
        if backend is None or (expected_target and selection.target != expected_target):
            return None
        return await backend.decide(
            request,
            ledger=self._ledger,
            project_name=project_name,
            user_id=user_id,
            segment_id=segment_id,
            evaluation_task_id=evaluation_task_id,
        )


active: DecisionService | None = None


async def active_target() -> EffectiveDecisionTarget | None:
    return await active.current_target() if active else None
