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


def issue_render_token(project: str, timeline: str, file: RenderDownload, locale: str) -> str:
    if not is_auth_enabled():
        return ""
    return jwt.encode(
        {
            "purpose": "render",
            "target": _target(project, timeline, file),
            "locale": locale,
            "exp": int(time.time()) + DOWNLOAD_TOKEN_EXPIRY_SECONDS,
            "jti": secrets.token_hex(16),
        },
        get_token_secret(),
        algorithm="HS256",
    )


def consume_render_token(token: str, project: str, timeline: str, file: RenderDownload) -> str | None:
    if not is_auth_enabled():
        return None
    payload = jwt.decode(token, get_token_secret(), algorithms=["HS256"])
    if payload.get("purpose") != "render" or payload.get("target") != _target(project, timeline, file):
        raise ValueError("render target mismatch")
    expires = payload.get("exp")
    identifier = payload.get("jti")
    if not isinstance(expires, int) or not isinstance(identifier, str) or not identifier:
        raise jwt.InvalidTokenError
    # 同一数据根的进程以签名内的唯一标识排他创建消费记录。只存摘要，不依赖凭证的编码形式。
    directory = DataRootLayout.current().render_downloads_dir
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(identifier.encode()).hexdigest()
    try:
        (directory / f"{expires}-{digest}").touch(exist_ok=False)
    except FileExistsError as exc:
        raise jwt.InvalidTokenError from exc
    # 校验后若跨过有效期，旧记录可能已被并发回收。新建成功也不能放行。
    now = time.time()
    if expires <= now:
        raise jwt.ExpiredSignatureError
    _remove_expired(directory, now)
    return payload["locale"]


def _remove_expired(directory: Path, now: float) -> None:
    with os.scandir(directory) as entries:
        for entry in entries:
            deadline, _, digest = entry.name.partition("-")
            if deadline.isdecimal() and len(digest) == 64 and int(deadline) <= now:
                # hard-delete: infra -- 过期凭证不再能兑换，回收其空标记
                Path(entry.path).unlink(missing_ok=True)
