"""将有序参考图转为供应商所需的图片值，保留请求中「图N」的序号。"""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from lib.backends.backend_runtime import read_reference_images
from lib.backends.external_image_inputs import ExternalImageUrlSession
from lib.backends.image_backends.base import ImageCapabilityError, ReferenceImage
from lib.backends.input_limits import excess_image_names

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletionContentPartImageParam


async def reference_values(
    refs: Sequence[ReferenceImage],
    model: str,
    session: ExternalImageUrlSession | None,
    *,
    raw_base64: bool = False,
    limit: int | None = None,
) -> list[str]:
    """校验并冻结路径后再签发 URL；内联编码在线程中执行，任一张不可读则整批报错。"""
    paths = tuple(ref.path for ref in refs)
    if not paths:
        return []
    if limit is not None and len(paths) > limit:
        raise ImageCapabilityError(
            "image_reference_images_exceeded",
            names=excess_image_names(limit, len(paths), paths),
            model=model,
            limit=limit,
            count=len(paths),
        )
    if session is not None:
        return await session.issue_urls([Path(path) for path in paths])

    def encode() -> list[str]:
        return [image.base64() if raw_base64 else image.data_uri() for image in read_reference_images(paths, model)]

    return await asyncio.to_thread(encode)


async def image_url_parts(
    refs: Sequence[ReferenceImage],
    model: str,
    session: ExternalImageUrlSession | None,
) -> list[ChatCompletionContentPartImageParam]:
    values = await reference_values(refs, model, session)
    return [{"type": "image_url", "image_url": {"url": value}} for value in values]
