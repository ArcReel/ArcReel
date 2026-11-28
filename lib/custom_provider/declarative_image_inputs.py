"""声明式调用端点的图片输入准备与外部图片 URL 租约编排（见 ``docs/adr/0131``）。

将「按槽位判定实际传输方式 → 对走 URL 的槽位跳过本地读字节并经统一供给服务签发限时 URL →
仅对走内联的槽位读取与编码 → 提交后按结果推进租约状态」收拢在一处，供
:class:`~lib.custom_provider.declarative_backend.DeclarativeVideoBackend` 与
:class:`~lib.custom_provider.declarative_image_backend.DeclarativeImageBackend` 共用。

``arcreel-market-core`` 保持纯净，不接触任何存储凭证、数据库或签名逻辑；本模块也通过
:func:`install_external_image_supply_adapter` 与 ``lib.material`` 解耦（遵循
``pyproject.toml`` ``[tool.importlinter]`` 分层契约，不把 ``lib.project`` / ``lib.video_runtime``
拉入 ``lib.custom_provider``）。
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import uuid
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from arcreel_market_core.endpoint_definition import (
    IMAGE_INPUT_SOURCES,
    AssetData,
    definition_media_type,
    effective_input_encoding,
    encode_inputs,
)
from arcreel_market_core.video_backend_contract import VideoCapabilityError
from lib.backends.backend_runtime import read_reference_images, read_video_image_slots
from lib.backends.image_errors import ImageCapabilityError
from lib.infra.async_thread import run_noninterruptible_async

logger = logging.getLogger(__name__)

ExternalImageHolderKind = Literal["ingest", "task", "trial_run"]
ExternalImageLeaseOutcome = Literal["rejected", "settled", "ambiguous"]


class ExternalImageSupplyAdapter(Protocol):
    """外部图片 URL 供给边界适配器，由 ``lib.material.external_image_supply`` 登记实现。"""

    async def ensure_ready(self, session_factory: async_sessionmaker[AsyncSession]) -> None: ...

    async def issue_url_for_path(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        path: Path,
        holder_kind: ExternalImageHolderKind,
        holder_id: str,
        data_root: Path | None,
    ) -> tuple[str, str]:
        """为图片路径签发外部 URL，返回 ``(url, lease_id)``；远端正式对象直签做到 ``GET=0, PUT=0``。"""
        ...

    async def mark_outcome(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        lease_ids: Sequence[str],
        outcome: ExternalImageLeaseOutcome,
    ) -> None: ...


_supply_adapter: ExternalImageSupplyAdapter | None = None


def install_external_image_supply_adapter(adapter: ExternalImageSupplyAdapter) -> None:
    """登记外部图片 URL 供给适配器（由 ``lib.material.external_image_supply`` 模块加载时调用）。"""
    global _supply_adapter
    _supply_adapter = adapter


def _require_supply_adapter() -> ExternalImageSupplyAdapter:
    if _supply_adapter is None:
        raise RuntimeError(
            "external image supply adapter not installed: lib.material.external_image_supply was never imported"
        )
    return _supply_adapter


@dataclass(frozen=True)
class ExternalImageLeaseContext:
    """外部图片 URL 租约的调用上下文（如试跑 ``trial_run:<id>``）。"""

    holder_kind: ExternalImageHolderKind
    holder_id: str
    session_factory: async_sessionmaker[AsyncSession] | None = None
    data_root: Path | None = None


_EXTERNAL_IMAGE_LEASE_CONTEXT: ContextVar[ExternalImageLeaseContext | None] = ContextVar(
    "declarative_external_image_lease_context",
    default=None,
)


@contextmanager
def external_image_lease_context(
    *,
    holder_kind: ExternalImageHolderKind,
    holder_id: str,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    data_root: Path | None = None,
) -> Generator[None]:
    """在当前异步上下文绑定外部图片 URL 租约持有方（试跑入口用 ``trial_run:<run_id>``）。"""
    token = _EXTERNAL_IMAGE_LEASE_CONTEXT.set(
        ExternalImageLeaseContext(
            holder_kind=holder_kind,
            holder_id=holder_id,
            session_factory=session_factory,
            data_root=data_root,
        )
    )
    try:
        yield
    finally:
        _EXTERNAL_IMAGE_LEASE_CONTEXT.reset(token)


def active_external_image_lease_context() -> ExternalImageLeaseContext | None:
    return _EXTERNAL_IMAGE_LEASE_CONTEXT.get()


@dataclass(frozen=True)
class PreparedDeclarativeInputs:
    """一次声明式提交准备好的模板输入与本次签发的外部图片租约。"""

    encoded: dict[str, str | list[str] | None]
    lease_ids: tuple[str, ...] = ()
    session_factory: async_sessionmaker[AsyncSession] | None = None


def definition_image_slot_uses_url(
    definition: Mapping[str, Any],
    slot: str,
    *,
    prefer_image_url: bool = False,
) -> bool:
    """该声明式定义在指定图片槽位上是否走外部图片 URL（供编排层按槽位跳过内联压缩）。"""
    if slot not in IMAGE_INPUT_SOURCES:
        return False
    declarations = definition.get("inputs") or {}
    return any(
        isinstance(decl, Mapping)
        and decl.get("source") == slot
        and effective_input_encoding(decl, prefer_url=prefer_image_url) == "url"
        for decl in declarations.values()
    )


def _default_session_factory() -> async_sessionmaker[AsyncSession]:
    from lib.db import async_session_factory

    return async_session_factory


def _audio_assets(paths: list[Path]) -> list[AssetData] | None:
    return [
        AssetData(mimetypes.guess_type(path.name)[0] or "application/octet-stream", path.read_bytes()) for path in paths
    ] or None


def _validate_declared_sources(
    definition: Mapping[str, Any],
    assets: Mapping[str, Path | list[Path] | None],
    *,
    provider: str,
    model: str,
) -> None:
    declarations = definition.get("inputs") or {}
    declared_sources = {declaration["source"] for declaration in declarations.values()}
    if assets.get("reference_images") and "reference_images" not in declared_sources:
        if definition_media_type(definition) == "image":
            raise ImageCapabilityError("image_capability_missing_i2i", provider=provider, model=model)
        raise VideoCapabilityError("video_reference_images_unsupported", model=model)
    if assets.get("start_image") is not None and "start_image" not in declared_sources:
        raise VideoCapabilityError("video_first_frame_unsupported", provider=provider, model=model)
    if assets.get("end_image") is not None and "end_image" not in declared_sources:
        raise VideoCapabilityError("video_last_frame_unsupported", provider=provider, model=model)


def _read_inline_images(
    definition: Mapping[str, Any],
    assets: Mapping[str, Path | list[Path] | None],
    *,
    inline_sources: set[str],
    remote_ref_indices: frozenset[int],
    model: str,
) -> dict[Path, Any]:
    if not (inline_sources & IMAGE_INPUT_SOURCES):
        return {}
    references = assets.get("reference_images")
    ref_paths = references if isinstance(references, list) else []
    if definition_media_type(definition) == "image":
        needed_refs = [path for idx, path in enumerate(ref_paths, 1) if idx not in remote_ref_indices]
        return {image.path: image for image in read_reference_images(needed_refs, model)}
    start = assets.get("start_image") if "start_image" in inline_sources else None
    end = assets.get("end_image") if "end_image" in inline_sources else None
    needed_ref_paths = ref_paths if "reference_images" in inline_sources else []
    return read_video_image_slots(
        Path(start) if isinstance(start, (str, Path)) else None,
        Path(end) if isinstance(end, (str, Path)) else None,
        needed_ref_paths,
        model,
        remote_indices=remote_ref_indices,
    )


async def prepare_declarative_inputs(
    definition: Mapping[str, Any],
    assets: Mapping[str, Path | list[Path] | None],
    *,
    provider: str,
    model: str,
    prefer_image_url: bool = False,
    reference_image_asset_uris: Sequence[str | None] | None = None,
    require_declared_inputs: bool = False,
    task_id: str | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    data_root: Path | None = None,
) -> PreparedDeclarativeInputs:
    """判定各槽位实际传输方式，按需签发外部图片 URL 或读取内联字节，并交给 ``encode_inputs`` 渲染。"""
    declarations: Mapping[str, Mapping[str, Any]] = definition.get("inputs") or {}
    if require_declared_inputs:
        _validate_declared_sources(definition, assets, provider=provider, model=model)

    eff_encodings = {
        name: effective_input_encoding(declaration, prefer_url=prefer_image_url)
        for name, declaration in declarations.items()
    }
    url_sources = {str(declarations[name]["source"]) for name, encoding in eff_encodings.items() if encoding == "url"}
    inline_sources = {
        str(declarations[name]["source"]) for name, encoding in eff_encodings.items() if encoding != "url"
    }

    references = assets.get("reference_images")
    ref_paths = list(references) if isinstance(references, list) else []
    asset_uris: list[str | None] | None = None
    if reference_image_asset_uris is not None and any(reference_image_asset_uris):
        if len(reference_image_asset_uris) != len(ref_paths):
            raise ValueError("reference_image_asset_uris must align with reference_images")
        asset_uris = list(reference_image_asset_uris)

    provider_asset_ref_indices = frozenset(idx for idx, uri in enumerate(asset_uris or (), 1) if uri is not None)

    url_targets: list[tuple[str, int | None, Path]] = []
    start_val = assets.get("start_image")
    if "start_image" in url_sources and isinstance(start_val, (str, Path)):
        url_targets.append(("start_image", None, Path(start_val)))
    end_val = assets.get("end_image")
    if "end_image" in url_sources and isinstance(end_val, (str, Path)):
        url_targets.append(("end_image", None, Path(end_val)))
    if "reference_images" in url_sources:
        for index, path in enumerate(ref_paths):
            if asset_uris is not None and asset_uris[index] is not None:
                continue
            url_targets.append(("reference_images", index, Path(path)))

    issued_urls_by_slot: dict[tuple[str, int | None], str] = {}
    issued_lease_ids: list[str] = []
    resolved_factory: async_sessionmaker[AsyncSession] | None = None

    if url_targets:
        adapter = _require_supply_adapter()
        active_ctx = active_external_image_lease_context()
        resolved_factory = (
            session_factory
            or (active_ctx.session_factory if active_ctx is not None else None)
            or _default_session_factory()
        )
        resolved_data_root = data_root or (active_ctx.data_root if active_ctx is not None else None)
        holder_kind: ExternalImageHolderKind = active_ctx.holder_kind if active_ctx is not None else "task"
        holder_id = active_ctx.holder_id if active_ctx is not None else (task_id or uuid.uuid4().hex)

        await adapter.ensure_ready(resolved_factory)

        try:
            for source_name, slot_index, path in url_targets:
                url, lease_id = await adapter.issue_url_for_path(
                    resolved_factory,
                    path=path,
                    holder_kind=holder_kind,
                    holder_id=holder_id,
                    data_root=resolved_data_root,
                )
                issued_urls_by_slot[(source_name, slot_index)] = url
                issued_lease_ids.append(lease_id)
        except BaseException:
            if issued_lease_ids:
                await finalize_declarative_leases(
                    PreparedDeclarativeInputs(
                        encoded={},
                        lease_ids=tuple(issued_lease_ids),
                        session_factory=resolved_factory,
                    ),
                    outcome="rejected",
                )
            raise

    try:
        inline_images = await asyncio.to_thread(
            _read_inline_images,
            definition,
            assets,
            inline_sources=inline_sources,
            remote_ref_indices=provider_asset_ref_indices,
            model=model,
        )
        raw_audio = assets.get("reference_audio_files")
        audio_paths = raw_audio if isinstance(raw_audio, list) else []
        audio_data = (
            await asyncio.to_thread(_audio_assets, audio_paths) if "reference_audio_files" in inline_sources else None
        )

        encoded: dict[str, str | list[str] | None] = {}
        for name, declaration in declarations.items():
            source = str(declaration["source"])
            eff = eff_encodings[name]
            raw_val = assets.get(source)
            prepared_asset: AssetData | str | Sequence[AssetData | str] | None
            if source == "reference_audio_files":
                prepared_asset = audio_data
            elif source == "reference_images":
                if not ref_paths:
                    prepared_asset = None
                else:
                    items: list[AssetData | str] = []
                    for index, path in enumerate(ref_paths):
                        if asset_uris is not None and asset_uris[index] is not None:
                            items.append(asset_uris[index] or "")
                        elif eff == "url":
                            items.append(issued_urls_by_slot[("reference_images", index)])
                        else:
                            img = inline_images[Path(path)]
                            items.append(AssetData(img.mime, img.content))
                    prepared_asset = items
            elif raw_val is None or isinstance(raw_val, list):
                prepared_asset = None
            elif eff == "url":
                prepared_asset = issued_urls_by_slot[(source, None)]
            else:
                img = inline_images[Path(raw_val)]
                prepared_asset = AssetData(img.mime, img.content)
            encoded.update(encode_inputs({name: declaration}, {source: prepared_asset}, prefer_url=prefer_image_url))

        if require_declared_inputs:
            missing = [name for name, value in encoded.items() if declarations[name].get("required") and not value]
            if missing:
                raise ValueError(f"required inputs are missing: {', '.join(sorted(missing))}")
    except BaseException:
        if issued_lease_ids:
            await finalize_declarative_leases(
                PreparedDeclarativeInputs(
                    encoded={},
                    lease_ids=tuple(issued_lease_ids),
                    session_factory=resolved_factory,
                ),
                outcome="rejected",
            )
        raise

    return PreparedDeclarativeInputs(
        encoded=encoded,
        lease_ids=tuple(issued_lease_ids),
        session_factory=resolved_factory,
    )


async def finalize_declarative_leases(
    prepared: PreparedDeclarativeInputs, *, outcome: ExternalImageLeaseOutcome
) -> None:
    """推进本次声明式调用签发的外部取图租约终态；清理记录失败不掩盖主流程结果。"""
    if not prepared.lease_ids or prepared.session_factory is None or _supply_adapter is None:
        return
    try:
        await run_noninterruptible_async(
            _supply_adapter.mark_outcome(
                prepared.session_factory,
                lease_ids=prepared.lease_ids,
                outcome=outcome,
            )
        )
    except Exception:
        logger.warning(
            "更新声明式外部取图租约终态失败 outcome=%s lease_count=%d",
            outcome,
            len(prepared.lease_ids),
            exc_info=True,
        )
