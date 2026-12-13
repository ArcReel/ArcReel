"""浏览器原生下载：短时凭证只对应一个剪辑文件，首次兑换后即失效。"""

import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Literal

import jwt
from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.manifest_types import StoryboardFormat
from lib.final_cut.basis import SubtitleMode
from lib.infra.data_root_layout import DataRootLayout
from lib.jianying_draft.basis import DraftNarration
from server.http.auth import DOWNLOAD_TOKEN_EXPIRY_SECONDS, get_token_secret, is_auth_enabled


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: int = Field(ge=1)


class CutDownload(_File):
    kind: Literal["final_cut"]
    narration: DraftNarration
    subtitles: SubtitleMode


class DraftDownload(_File):
    kind: Literal["jianying_draft"]
    narration: DraftNarration
    draft_path: str
    jianying_version: Literal["5", "6"]


class BoardDownload(_File):
    kind: StoryboardFormat
    revision: int | None = Field(default=None, ge=1)


type RenderDownload = CutDownload | DraftDownload | BoardDownload


def _target(project: str, timeline: str, file: RenderDownload) -> str:
    # 本机草稿路径等输入不写入凭证或运行目录。
    data = json.dumps([project, timeline, file.model_dump(mode="json")], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def _marker(token: str, expires: int) -> Path:
    return DataRootLayout.current().render_downloads_dir / f"{expires}-{hashlib.sha256(token.encode()).hexdigest()}"


def issue_render_token(project: str, timeline: str, file: RenderDownload, locale: str) -> str:
    if not is_auth_enabled():
        return ""
    now = int(time.time())
    expires = now + DOWNLOAD_TOKEN_EXPIRY_SECONDS
    token = jwt.encode(
        {
            "purpose": "render",
            "target": _target(project, timeline, file),
            "locale": locale,
            "exp": expires,
            "jti": secrets.token_hex(16),
        },
        get_token_secret(),
        algorithm="HS256",
    )
    marker = _marker(token, expires)
    marker.parent.mkdir(parents=True, exist_ok=True)
    # 只有签发会新增文件。下次签发回收未兑换且已过期的标记。
    with os.scandir(marker.parent) as entries:
        for entry in entries:
            deadline, _, digest = entry.name.partition("-")
            if deadline.isdecimal() and len(digest) == 64 and int(deadline) <= now:
                # hard-delete: infra -- 回收过期的空授权标记
                Path(entry.path).unlink(missing_ok=True)
    marker.touch(exist_ok=False)
    return token


def consume_render_token(token: str, project: str, timeline: str, file: RenderDownload) -> str | None:
    if not is_auth_enabled():
        return None
    payload = jwt.decode(token, get_token_secret(), algorithms=["HS256"])
    if payload.get("purpose") != "render" or payload.get("target") != _target(project, timeline, file):
        raise ValueError("render target mismatch")
    # 同一数据根的所有进程都要先原子删除同一标记，只有一个请求能进入快照或打包。
    try:
        # hard-delete: infra -- 原子兑换一次性授权标记
        _marker(token, int(payload["exp"])).unlink()
    except FileNotFoundError as exc:
        raise jwt.InvalidTokenError from exc
    return payload["locale"]
