"""请求投影里的供应商素材关联核对：读侧与执行侧各一份实现，共用同一套选择规则。

选择规则只有一份（:mod:`lib.asset_library.generation_inputs`）。读侧（接收任务、批量预览、报价）以当前配置装配的
调用通道求素材库范围，执行侧以实际调用通道求范围。同一份配置与同一批图片得到同一结论：适用的关联尚未可用或
入库失败时，两侧报同一个问题码与参数，提交前就能指出；执行时暂存参考图之后，再按实发字节核对一次。

核对只产生阻断问题，不改变请求投影的其余事实，也不进入产物时效依据。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.asset_library.bindings import AssetLibraryScope
from lib.asset_library.generation_inputs import (
    ProviderAssetLinkUnavailableError,
    ReferenceImageSource,
    backend_call_scope,
    choose_in_scope,
    reference_image_sources,
)
from lib.generation.video_request_facts import VideoRequestFacts
from lib.infra.path_safety import PathTraversalError
from lib.script.reference_video.request_projection import (
    ProjectionProblem,
    ReferenceAssetLinkCheck,
    ResolvedReferenceAsset,
)

if TYPE_CHECKING:
    from lib.config.resolver import ConfigResolver

logger = logging.getLogger(__name__)


def asset_link_problem(error: ProviderAssetLinkUnavailableError) -> ProjectionProblem:
    """关联不可用折成投影的阻断问题：问题码与参数原样保留，提示与执行期失败一致。"""
    return ProjectionProblem(code=error.code, blocking=True, params=tuple(error.params.items()))


async def _sources(project_path: Path, assets: Sequence[ResolvedReferenceAsset]) -> list[ReferenceImageSource] | None:
    """将要发出的参考图按当下字节给出来源；有图片在可用性判定之后被移走时为 None，由缺图判定报出。"""
    images = [(asset.path, str(asset.reference.name)) for asset in assets]
    try:
        return await asyncio.to_thread(reference_image_sources, project_path, images)
    except (OSError, PathTraversalError):
        return None


async def _check_with(
    choose: Callable[[Sequence[ReferenceImageSource]], Awaitable[object]],
    project_path: Path,
    assets: Sequence[ResolvedReferenceAsset],
) -> ProjectionProblem | None:
    sources = await _sources(project_path, assets)
    if sources is None:
        return None
    try:
        await choose(sources)
    except ProviderAssetLinkUnavailableError as exc:
        return asset_link_problem(exc)
    return None


def lane_asset_link_check(
    *,
    choose: Callable[[Sequence[ReferenceImageSource]], Awaitable[object]],
    project_path: Path,
) -> ReferenceAssetLinkCheck:
    """执行侧：用实际调用通道的选择核对，``choose`` 即 ``MediaGenerator.choose_reference_image_assets``。"""

    async def check(facts: VideoRequestFacts, assets: Sequence[ResolvedReferenceAsset]) -> ProjectionProblem | None:
        del facts
        return await _check_with(choose, project_path, assets)

    return check


def configured_asset_link_check(
    *,
    project_path: Path,
    resolver: ConfigResolver,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> ReferenceAssetLinkCheck:
    """读侧：按投影所落桶的执行模型，以当前配置装配调用通道求素材库范围与外部图片 URL 需求。

    同一个核对内每个执行模型只装配一次，批量调用方整批共用一份。装配不出调用通道（凭证缺失、模型已不可用）时
    按没有范围处理，这类问题由视频请求事实或执行时的装配报出。
    只有当本次请求实际存在需要走外部图片 URL 的参考图（即未命中可用 ``asset://``）时，才校验外部图片 URL 供给是否就绪；
    处理中或失败的素材关联仍按 ADR 0113 优先阻断，绝不回退为 URL。
    """
    scopes: dict[tuple[str, str], tuple[AssetLibraryScope | None, bool]] = {}

    def sessions() -> async_sessionmaker[AsyncSession]:
        if session_factory is not None:
            return session_factory
        from lib.db import async_session_factory

        return async_session_factory

    async def info_for(facts: VideoRequestFacts) -> tuple[AssetLibraryScope | None, bool]:
        key = (facts.provider_id, facts.model_id)
        if key not in scopes:
            scopes[key] = await _configured_scope_and_url(facts, resolver, sessions())
        return scopes[key]

    async def check(facts: VideoRequestFacts, assets: Sequence[ResolvedReferenceAsset]) -> ProjectionProblem | None:
        if not assets:
            return None
        scope, uses_ref_url = await info_for(facts)
        if scope is None and not uses_ref_url:
            return None

        needs_external_url = uses_ref_url
        if scope is not None:
            sources = await _sources(project_path, assets)
            if sources is None:
                return None
            try:
                choices = await choose_in_scope(
                    sessions(), scope=scope, project_name=project_path.name, project_path=project_path, sources=sources
                )
            except ProviderAssetLinkUnavailableError as exc:
                return asset_link_problem(exc)
            needs_external_url = uses_ref_url and any(choice is None for choice in choices)

        if needs_external_url:
            from lib.material.external_image_supply import (
                ExternalImageSupplyUnavailableError,
                ensure_external_image_supply_ready,
            )
            from lib.material.formal_objects import ObjectStorageRelocatingError

            try:
                async with sessions()() as session:
                    await ensure_external_image_supply_ready(session)
            except (ExternalImageSupplyUnavailableError, ObjectStorageRelocatingError) as exc:
                return ProjectionProblem(code=exc.key, blocking=True)
        return None

    return check


async def _configured_scope_and_url(
    facts: VideoRequestFacts, resolver: ConfigResolver, session_factory: async_sessionmaker[AsyncSession]
) -> tuple[AssetLibraryScope | None, bool]:
    from lib.config.resolver import ProviderModel
    from lib.video_runtime.assembly import assemble_video, video_spec_uses_image_url
    from lib.video_runtime.resolution import VideoRuntime

    try:
        target = await VideoRuntime(resolver).materialized(ProviderModel(facts.provider_id, facts.model_id))
        uses_ref_url = video_spec_uses_image_url(target.spec, "reference_images")
        backend = await assemble_video(target.spec)
    except Exception:
        logger.debug(
            "读侧装配视频调用通道失败，按没有素材库范围核对 provider=%s model=%s",
            facts.provider_id,
            facts.model_id,
            exc_info=True,
        )
        return None, False
    return await backend_call_scope(session_factory, backend), uses_ref_url


__all__ = ["asset_link_problem", "configured_asset_link_check", "lane_asset_link_check"]
