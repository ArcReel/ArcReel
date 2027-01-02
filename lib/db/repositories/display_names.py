"""供应商与模型的显示名：内置的取注册表名称，自定义的取用户填写的名称。

用量报表与失败文案共用这里的查名逻辑。名称在读取时现查，不在写入失败或记账时快照（迁移前已删除的
历史 ``agent-<id>`` 除外，可回落历史非敏感展示名）：供应商改名后旧记录跟着显示新名字，语言也跟随读取它的请求。
全量目录按引擎 + 语言 + 目录版本做有界短 TTL 缓存，写自定义供应商/模型/Agent 时经事务提交钩子立即失效，
未提交会话旁路缓存以保留 autoflush 与回滚语义。
"""

import threading
from collections import OrderedDict
from collections.abc import Mapping
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.providers import PROVIDER_ANTHROPIC, PROVIDER_GEMINI
from lib.db.models.api_call import ApiCall
from lib.db.read_cache import engine_for_session, get_db_read_cache, session_is_clean_for
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.i18n import DEFAULT_LOCALE, _, translate_or
from lib.i18n.display_names import DisplayNames, agent_provider_id, is_agent_provider

LEGACY_ANTHROPIC_PROVIDER_ID = "legacy-anthropic"
_LEGACY_PROVIDER_DISPLAY_NAMES = {
    PROVIDER_GEMINI: "Gemini",
    PROVIDER_ANTHROPIC: "Anthropic",
}


class _BuiltinDisplayNamesParts(NamedTuple):
    catalog_data: object
    app_version: str
    user_added_rev: int
    providers: dict[str, str]
    models: dict[tuple[str, str], str]
    entries: dict[str, str]
    deleted_provider: str
    deleted_agent_provider: str


_BUILTIN_PARTS_LOCK = threading.Lock()
_BUILTIN_PARTS_CACHE: OrderedDict[str, _BuiltinDisplayNamesParts] = OrderedDict()
_BUILTIN_PARTS_LIMIT = 16


def _builtin_parts(locale: str) -> _BuiltinDisplayNamesParts:
    """按 ``(catalog_data, app_version, user_added_rev, locale)`` 复用内置显示名部分。

    使用只读 ``catalog.model_display_names``，避免每次构造复制全部 ``CatalogModel``。
    """
    from lib.catalog import query as catalog
    from lib.config.registry import PROVIDER_REGISTRY

    data = catalog.catalog_data()
    version = catalog.app_version()
    user_rev = catalog.user_added_revision()

    with _BUILTIN_PARTS_LOCK:
        cached = _BUILTIN_PARTS_CACHE.get(locale)
        if (
            cached is not None
            and cached.catalog_data is data
            and cached.app_version == version
            and cached.user_added_rev == user_rev
        ):
            _BUILTIN_PARTS_CACHE.move_to_end(locale)
            return cached

    providers: dict[str, str] = dict(_LEGACY_PROVIDER_DISPLAY_NAMES)
    providers[LEGACY_ANTHROPIC_PROVIDER_ID] = translate_or(
        "provider_name_legacy_anthropic", "Anthropic (Legacy Agent)", locale
    )
    models: dict[tuple[str, str], str] = {}
    for provider_id, meta in PROVIDER_REGISTRY.items():
        providers[provider_id] = translate_or(f"provider_name_{provider_id}", meta.display_name, locale)
        for model_id, display_name in catalog.model_display_names(provider_id).items():
            models[(provider_id, model_id)] = display_name
    entry_names: dict[str, set[str]] = {}
    for entry in data.entries:
        entry_names.setdefault(catalog.entry_ref(entry), set()).add(entry.display_name)
    entries = {ref: next(iter(names)) for ref, names in entry_names.items() if len(names) == 1}
    parts = _BuiltinDisplayNamesParts(
        catalog_data=data,
        app_version=version,
        user_added_rev=user_rev,
        providers=providers,
        models=models,
        entries=entries,
        deleted_provider=_("deleted_provider_display_name", locale=locale),
        deleted_agent_provider=_("deleted_agent_provider_display_name", locale=locale),
    )

    with _BUILTIN_PARTS_LOCK:
        _BUILTIN_PARTS_CACHE[locale] = parts
        _BUILTIN_PARTS_CACHE.move_to_end(locale)
        while len(_BUILTIN_PARTS_CACHE) > _BUILTIN_PARTS_LIMIT:
            _BUILTIN_PARTS_CACHE.popitem(last=False)
    return parts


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


async def _historical_api_call_provider_names(
    session: AsyncSession, provider_ids: set[str] | None = None
) -> dict[str, str]:
    """按供应商取最近一次回填的非敏感显示名，供已迁出或删除的智能体接入使用。"""
    latest_ids = (
        select(func.max(ApiCall.id)).where(ApiCall.provider_display_name.is_not(None)).group_by(ApiCall.provider)
    )
    if provider_ids is not None:
        latest_ids = latest_ids.where(ApiCall.provider.in_(provider_ids))
    stmt = select(ApiCall.provider, ApiCall.provider_display_name).where(ApiCall.id.in_(latest_ids))
    return {pid: label.strip() for pid, label in await session.execute(stmt) if label and label.strip()}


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
    parts = _builtin_parts(locale)
    return DisplayNames(
        providers={**parts.providers, **custom_providers, **(agent_providers or {})},
        models={**parts.models, **custom_models},
        deleted_provider=parts.deleted_provider,
        deleted_agent_provider=parts.deleted_agent_provider,
        entries=parts.entries,
    )


async def load_display_names(session: AsyncSession, locale: str) -> DisplayNames:
    """按 ``locale`` 成文的全量显示名目录；自定义供应商与模型用用户填写的名称，停用的模型同样收录。"""
    from lib.catalog import query as catalog

    engine = engine_for_session(session)
    use_cache = engine is not None and session_is_clean_for(session, "display_names")
    cache = get_db_read_cache() if use_cache else None
    data = catalog.catalog_data()
    version = catalog.app_version()
    user_rev = catalog.user_added_revision()
    generation = 0

    if cache is not None and engine is not None:
        cached, generation = cache.get_display_names(
            engine,
            locale,
            catalog_data=data,
            app_version=version,
            user_added_rev=user_rev,
        )
        if cached is not None:
            return cached

    custom_providers: dict[str, str] = {}
    custom_models: dict[tuple[str, str], str] = {}
    for provider, provider_models in await CustomProviderRepository(session).list_providers_with_models():
        provider_id = provider.provider_id
        custom_providers[provider_id] = provider.display_name
        for model in provider_models:
            custom_models[(provider_id, model.model_id)] = model.display_name

    live_agents = await _agent_provider_names(session)
    historical_agents = await _historical_api_call_provider_names(session)

    names = build_display_names(
        locale,
        custom_providers=custom_providers,
        custom_models=custom_models,
        agent_providers={**historical_agents, **live_agents},
    )

    if cache is not None and engine is not None and session_is_clean_for(session, "display_names"):
        cache.put_display_names(
            engine,
            locale,
            catalog_data=data,
            app_version=version,
            user_added_rev=user_rev,
            names=names,
            expected_generation=generation,
        )

    return names
