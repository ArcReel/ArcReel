"""请求级语言解析：从 ``Accept-Language`` 取语言，注入路由的 translator 与显示名目录。

文案表与按语言成文（``_`` / ``translate_or``）在 ``lib.i18n``，与 HTTP 框架无关；
这里只做把请求映射到语言的那一层。
"""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from lib.db import async_session_factory, get_async_session
from lib.db.repositories.display_names import load_display_names
from lib.i18n import DEFAULT_LOCALE, SUPPORTED_LOCALES, _
from lib.i18n.display_names import DisplayNames
from server.http.negotiation import weighted_tokens
from server.services.system.display_names import (
    builtin_display_names as _builtin_display_names,
)
from server.services.system.display_names import (
    load_display_names_or_builtin,
)


def get_locale(request: Request) -> str:
    """Prefer higher weights, preserving request order for ties between supported languages."""
    weights: dict[str, float] = {}
    for token, quality in weighted_tokens(request.headers.getlist("accept-language")):
        lang = token.partition("-")[0]
        if lang in SUPPORTED_LOCALES or lang == "*":
            weights[lang] = max(quality, weights.get(lang, 0))
    wildcard = weights.pop("*", 0)
    if wildcard:
        for lang in SUPPORTED_LOCALES:
            weights.setdefault(lang, wildcard)

    preferred = max(weights, key=weights.__getitem__, default=DEFAULT_LOCALE)
    return preferred if weights.get(preferred, 0) > 0 else DEFAULT_LOCALE


def get_translator(request: Request) -> Callable[..., str]:
    """Dependency to get a translator function for the current request."""
    locale = get_locale(request)

    def translate(key: str, **kwargs: Any) -> str:
        return _(key, locale=locale, **kwargs)

    return translate


Translator = Annotated[Callable[..., str], Depends(get_translator)]

Locale = Annotated[str, Depends(get_locale)]


async def get_display_names(request: Request, session: AsyncSession = Depends(get_async_session)) -> DisplayNames:
    """路由依赖：按请求语言加载供应商与模型的显示名目录；查询失败时退回内置名称。"""
    return await load_display_names_or_builtin(session, get_locale(request))


async def request_display_names(request: Request) -> DisplayNames:
    """app 级异常处理器按请求语言加载目录；查询或会话失败时保留原错误，退回内置名称。"""
    locale = get_locale(request)
    try:
        async with async_session_factory() as session:
            return await load_display_names(session, locale)
    except Exception:
        return _builtin_display_names(locale)


DisplayNamesCatalog = Annotated[DisplayNames, Depends(get_display_names)]
