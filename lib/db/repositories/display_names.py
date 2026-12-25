"""供应商与模型的显示名：内置的取注册表名称，自定义的取用户填写的名称。

用量报表与失败文案共用这里的查名逻辑。名称在读取时现查，不在写入失败或记账时快照（迁移前已删除的
历史 ``agent-<id>`` 除外，可回落历史非敏感展示名）：供应商改名后旧记录跟着显示新名字，语言也跟随读取它的请求。
"""

import threading
import time
import weakref
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import Engine, TextClause, event, func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session

from lib.backends.providers import PROVIDER_ANTHROPIC, PROVIDER_GEMINI
from lib.db.models.agent import Agent
from lib.db.models.api_call import ApiCall
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.i18n import DEFAULT_LOCALE, _, translate_or
from lib.i18n.display_names import DisplayNames, agent_provider_id, is_agent_provider

LEGACY_ANTHROPIC_PROVIDER_ID = "legacy-anthropic"
_LEGACY_PROVIDER_DISPLAY_NAMES = {
    PROVIDER_GEMINI: "Gemini",
    PROVIDER_ANTHROPIC: "Anthropic",
}

_DISPLAY_NAMES_TABLES = frozenset({"custom_provider", "custom_provider_model", "agents"})
_DISPLAY_NAMES_CACHE_TTL_SECONDS = 8.0
_SESSION_DIRTY_KEY = "display_names_changed"


@dataclass(frozen=True, slots=True)
class _DisplayNamesCacheEntry:
    value: DisplayNames
    epoch: int
    catalog_id: int
    expires_at: float


_cache_lock = threading.Lock()
_display_names_epoch = 0
_display_names_cache: weakref.WeakKeyDictionary[Engine, dict[str, _DisplayNamesCacheEntry]] = (
    weakref.WeakKeyDictionary()
)


def display_names_epoch() -> int:
    """Return the current process-local mutation epoch for display-name entities."""
    with _cache_lock:
        return _display_names_epoch


def invalidate_display_names_cache() -> None:
    """Force-invalidate all cached ``DisplayNames`` entries in this process."""
    global _display_names_epoch
    with _cache_lock:
        _display_names_epoch += 1
        _display_names_cache.clear()


def _is_api_call_display_name_dirty(obj: ApiCall, *, is_new_or_deleted: bool) -> bool:
    if is_new_or_deleted:
        return obj.provider_display_name is not None
    state = inspect(obj)
    return state.attrs.provider_display_name.history.has_changes()


@event.listens_for(Session, "after_flush")
def _track_display_names_orm_flush(session: Session, _flush_context: object) -> None:
    if session.info.get(_SESSION_DIRTY_KEY):
        return
    for obj in (*session.new, *session.deleted):
        if isinstance(obj, (CustomProvider, CustomProviderModel, Agent)):
            session.info[_SESSION_DIRTY_KEY] = True
            return
        if isinstance(obj, ApiCall) and _is_api_call_display_name_dirty(obj, is_new_or_deleted=True):
            session.info[_SESSION_DIRTY_KEY] = True
            return
    for obj in session.dirty:
        if isinstance(obj, (CustomProvider, CustomProviderModel, Agent)):
            session.info[_SESSION_DIRTY_KEY] = True
            return
        if isinstance(obj, ApiCall) and _is_api_call_display_name_dirty(obj, is_new_or_deleted=False):
            session.info[_SESSION_DIRTY_KEY] = True
            return


def _dml_touches_column(stmt: object, params: object, column_name: str) -> bool:
    values = getattr(stmt, "_values", None)
    if isinstance(values, Mapping) and any(getattr(col, "name", col) == column_name for col in values):
        return True
    multi_values = getattr(stmt, "_multi_values", None)
    if multi_values:
        for batch in multi_values:
            if isinstance(batch, Mapping) and any(getattr(col, "name", col) == column_name for col in batch):
                return True
            if isinstance(batch, (list, tuple)):
                for item in batch:
                    if isinstance(item, Mapping) and any(getattr(col, "name", col) == column_name for col in item):
                        return True
    if isinstance(params, Mapping):
        return column_name in params
    if isinstance(params, (list, tuple)):
        return any(isinstance(item, Mapping) and column_name in item for item in params)
    return False


@event.listens_for(Session, "do_orm_execute")
def _track_display_names_core_dml(orm_execute_state: ORMExecuteState) -> None:
    session = orm_execute_state.session
    if session.info.get(_SESSION_DIRTY_KEY):
        return
    stmt = orm_execute_state.statement
    if orm_execute_state.is_insert or orm_execute_state.is_update or orm_execute_state.is_delete:
        table = getattr(stmt, "table", None)
        table_name = getattr(table, "name", None)
        if table_name in _DISPLAY_NAMES_TABLES or (
            table_name == "api_calls"
            and (
                orm_execute_state.is_delete
                or _dml_touches_column(stmt, orm_execute_state.parameters, "provider_display_name")
            )
        ):
            session.info[_SESSION_DIRTY_KEY] = True
    elif isinstance(stmt, TextClause):
        sql = stmt.text.lstrip()
        if sql[:6].upper() in ("INSERT", "UPDATE", "DELETE"):
            low = sql.lower()
            if any(token in low for token in ("custom_provider", "agents", "provider_display_name")):
                session.info[_SESSION_DIRTY_KEY] = True


@event.listens_for(Session, "after_commit")
def _advance_display_names_epoch(session: Session) -> None:
    global _display_names_epoch
    if session.info.pop(_SESSION_DIRTY_KEY, False):
        with _cache_lock:
            _display_names_epoch += 1


@event.listens_for(Session, "after_soft_rollback")
def _discard_display_names_epoch_flag(session: Session, previous_transaction: object) -> None:
    if not getattr(previous_transaction, "nested", False):
        session.info.pop(_SESSION_DIRTY_KEY, None)


def _builtin_provider_name(provider_id: str, *, locale: str = DEFAULT_LOCALE) -> str | None:
    """内置供应商（含存量裸值）在注册表里的名称；不是内置供应商时返回 ``None``。"""
    from lib.config.registry import PROVIDER_REGISTRY

    if provider_id == LEGACY_ANTHROPIC_PROVIDER_ID:
        return translate_or("provider_name_legacy_anthropic", "Anthropic (Legacy Agent)", locale)
    meta = PROVIDER_REGISTRY.get(provider_id)
    return meta.display_name if meta else _LEGACY_PROVIDER_DISPLAY_NAMES.get(provider_id)


async def _agent_provider_names(session: AsyncSession) -> dict[str, str]:
    """``agent-<Agent id>`` → 智能体接入当前的显示名。"""
    return {
        agent_provider_id(agent.id): agent.display_name
        for agent in await AgentRepository(session).list_for_user()
        if agent.source_kind != "provider"
    }


async def _historical_api_call_provider_names(session: AsyncSession, provider_ids: set[str]) -> dict[str, str]:
    """查询历史 ``api_calls`` 上回填的非敏感供应商显示名（用于已迁出/删除的历史 ``agent-<id>``）。"""
    if not provider_ids:
        return {}
    latest_ids = (
        select(func.max(ApiCall.id))
        .where(ApiCall.provider.in_(provider_ids), ApiCall.provider_display_name.is_not(None))
        .group_by(ApiCall.provider)
    )
    stmt = select(ApiCall.provider, ApiCall.provider_display_name).where(ApiCall.id.in_(latest_ids))
    names: dict[str, str] = {}
    for provider_id, label in (await session.execute(stmt)).all():
        if provider_id not in names and isinstance(label, str) and label.strip():
            names[provider_id] = label.strip()
    return names


async def provider_display_names(
    session: AsyncSession, provider_ids: set[str], *, locale: str = DEFAULT_LOCALE
) -> dict[str, str]:
    """供应商 id → 显示名；查不到的（含畸形 id，如 ``"custom-abc"``）回退 id 本身。

    内置供应商取注册表名称。``agent-<凭证 id>`` 优先取当前直连的显示名，不存在时取迁移回填的
    历史显示名，再兜底按 ``locale`` 给出「已删除的 Agent 供应商」。
    """
    agent_ids = {provider_id for provider_id in provider_ids if is_agent_provider(provider_id)}
    agents: dict[str, str] = {}
    if agent_ids:
        known = await _agent_provider_names(session)
        missing_agent_ids = agent_ids - known.keys()
        historical = await _historical_api_call_provider_names(session, missing_agent_ids) if missing_agent_ids else {}
        deleted = _("deleted_agent_provider_display_name", locale=locale)
        agents = {
            provider_id: known.get(provider_id) or historical.get(provider_id) or deleted for provider_id in agent_ids
        }
    builtin = {
        provider_id: _builtin_provider_name(provider_id, locale=locale)
        for provider_id in provider_ids
        if provider_id not in agent_ids
    }
    custom: dict[str, str] = {}
    if None in builtin.values():
        custom = {cp.provider_id: cp.display_name for cp in await CustomProviderRepository(session).list_providers()}
    return {
        **agents,
        **{provider_id: name or custom.get(provider_id, provider_id) for provider_id, name in builtin.items()},
    }


def build_display_names(
    locale: str,
    *,
    custom_providers: Mapping[str, str],
    custom_models: Mapping[tuple[str, str], str],
    agent_providers: Mapping[str, str] | None = None,
) -> DisplayNames:
    """在注册表与模型目录的内置名称之上合入自定义供应商与模型的名称，按 ``locale`` 成文。"""
    from lib.catalog import query as catalog
    from lib.config.registry import PROVIDER_REGISTRY

    providers: dict[str, str] = dict(_LEGACY_PROVIDER_DISPLAY_NAMES)
    providers[LEGACY_ANTHROPIC_PROVIDER_ID] = translate_or(
        "provider_name_legacy_anthropic", "Anthropic (Legacy Agent)", locale
    )
    models: dict[tuple[str, str], str] = {}
    for provider_id, meta in PROVIDER_REGISTRY.items():
        providers[provider_id] = translate_or(f"provider_name_{provider_id}", meta.display_name, locale)
        for model_id, info in catalog.list_models(provider_id).items():
            models[(provider_id, model_id)] = info.display_name
    entry_names: dict[str, set[str]] = {}
    for entry in catalog.catalog_data().entries:
        entry_names.setdefault(catalog.entry_ref(entry), set()).add(entry.display_name)
    return DisplayNames(
        providers={**providers, **custom_providers, **(agent_providers or {})},
        models={**models, **custom_models},
        deleted_provider=_("deleted_provider_display_name", locale=locale),
        deleted_agent_provider=_("deleted_agent_provider_display_name", locale=locale),
        entries={ref: next(iter(names)) for ref, names in entry_names.items() if len(names) == 1},
    )


async def load_display_names(session: AsyncSession, locale: str) -> DisplayNames:
    """按 ``locale`` 成文的全量显示名目录；自定义供应商与模型用用户填写的名称，停用的模型同样收录。"""
    from lib.catalog import query as catalog

    bind = session.get_bind()
    cache_engine: Engine | None = (
        bind if isinstance(bind, Engine) and not session.sync_session.info.get(_SESSION_DIRTY_KEY) else None
    )
    catalog_id = id(catalog.catalog_data())
    start_epoch = 0
    if cache_engine is not None:
        now = time.monotonic()
        with _cache_lock:
            start_epoch = _display_names_epoch
            bucket = _display_names_cache.get(cache_engine)
            entry = bucket.get(locale) if bucket is not None else None
            if (
                entry is not None
                and entry.epoch == start_epoch
                and entry.catalog_id == catalog_id
                and entry.expires_at > now
            ):
                return entry.value

    custom_providers: dict[str, str] = {}
    custom_models: dict[tuple[str, str], str] = {}
    for provider, provider_models in await CustomProviderRepository(session).list_providers_with_models():
        provider_id = provider.provider_id
        custom_providers[provider_id] = provider.display_name
        for model in provider_models:
            custom_models[(provider_id, model.model_id)] = model.display_name

    live_agents = await _agent_provider_names(session)
    latest_ids = (
        select(func.max(ApiCall.id)).where(ApiCall.provider_display_name.is_not(None)).group_by(ApiCall.provider)
    )
    stmt = select(ApiCall.provider, ApiCall.provider_display_name).where(ApiCall.id.in_(latest_ids))
    historical_agents: dict[str, str] = {}
    for pid, label in (await session.execute(stmt)).all():
        if pid not in live_agents and pid not in historical_agents and isinstance(label, str) and label.strip():
            historical_agents[pid] = label.strip()

    result = build_display_names(
        locale,
        custom_providers=custom_providers,
        custom_models=custom_models,
        agent_providers={**historical_agents, **live_agents},
    )

    if cache_engine is not None and not session.sync_session.info.get(_SESSION_DIRTY_KEY):
        with _cache_lock:
            if _display_names_epoch == start_epoch:
                bucket = _display_names_cache.setdefault(cache_engine, {})
                bucket[locale] = _DisplayNamesCacheEntry(
                    value=result,
                    epoch=start_epoch,
                    catalog_id=catalog_id,
                    expires_at=time.monotonic() + _DISPLAY_NAMES_CACHE_TTL_SECONDS,
                )

    return result
