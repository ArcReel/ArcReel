"""按语言加载供应商与模型的显示名目录；查询失败时安全回落至内置名称。"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from lib.db.repositories.display_names import build_display_names, load_display_names
from lib.i18n.display_names import DisplayNames

logger = logging.getLogger(__name__)


def builtin_display_names(locale: str) -> DisplayNames:
    """目录加载失败时的退路：只认内置供应商与模型，自定义供应商显示泛称。"""
    logger.warning("显示名目录加载失败，使用内置名称", exc_info=True)
    return build_display_names(locale, custom_providers={}, custom_models={})


async def load_display_names_or_builtin(session: AsyncSession, locale: str) -> DisplayNames:
    """在会话里按语言加载显示名目录；查询失败时退回内置名称。"""
    try:
        return await load_display_names(session, locale)
    except Exception:
        await session.rollback()
        return builtin_display_names(locale)


__all__ = ["builtin_display_names", "load_display_names_or_builtin"]
