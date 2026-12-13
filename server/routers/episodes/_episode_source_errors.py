"""本集原文读写失败的 HTTP 映射。"""

from fastapi import HTTPException

from lib.episode.episode_source_commands import EpisodeSourceError
from server.http.i18n import Translator

_STATUS: dict[str, int] = {
    "episode_source_conflict": 409,
    "source_cut_conflict": 409,
    "whole_source_unavailable": 503,
    "source_file_not_found": 404,
    "episode_not_found": 404,
    "source_name_reserved": 400,
    "episode_source_symlink": 409,
}


def episode_source_http_error(
    exc: EpisodeSourceError, _t: Translator, *, episode: int | None = None, filename: str | None = None
) -> HTTPException:
    """``EpisodeSourceError`` 对应的 ``HTTPException``；未登记的原因码按内容不合格落 422。"""
    key = "episode_source_episode_not_found" if exc.code == "episode_not_found" else exc.code
    params = {name: value for name, value in (("episode", episode), ("filename", filename)) if value is not None}
    return HTTPException(status_code=_STATUS.get(exc.code, 422), detail=_t(key, **params))


__all__ = ["episode_source_http_error"]
