"""图像和视频后端共用的外部图片签发替身及远程图片描述符。"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from lib.backends.external_image_inputs import ExternalImageHolderKind, ExternalImageLeaseOutcome
from lib.material.frozen_images import FrozenImageDescriptor
from lib.material.storage import ObjectLocator


class FakeSupplyAdapter:
    def __init__(self) -> None:
        self.base_url = "https://signed.example.invalid/media"
        self.issued_paths: list[Path] = []
        self.outcomes: list[tuple[tuple[str, ...], ExternalImageLeaseOutcome]] = []

    async def ensure_ready(self, session_factory: Any) -> None:
        return None

    async def issue_url_for_path(
        self,
        session_factory: Any,
        *,
        path: Path,
        holder_kind: ExternalImageHolderKind,
        holder_id: str,
        data_root: Path | None,
    ) -> tuple[str, str]:
        self.issued_paths.append(path)
        idx = len(self.issued_paths)
        return f"{self.base_url}/{idx}-{path.name}?sig=ok", f"lease-{idx}"

    async def mark_outcome(
        self,
        session_factory: Any,
        *,
        lease_ids: Sequence[str],
        outcome: ExternalImageLeaseOutcome,
    ) -> None:
        self.outcomes.append((tuple(lease_ids), outcome))


def use_fake_url_supply(monkeypatch: pytest.MonkeyPatch) -> FakeSupplyAdapter:
    adapter = FakeSupplyAdapter()
    monkeypatch.setattr("lib.backends.external_image_inputs._supply_adapter", adapter)
    return adapter


def make_image(path: Path, *, size: tuple[int, int] = (64, 64), fmt: str = "PNG") -> Path:
    Image.new("RGB", size, (180, 90, 50)).save(path, format=fmt)
    return path


def remote_descriptor(path: Path, size: int) -> FrozenImageDescriptor:
    return FrozenImageDescriptor(
        handle_path=path,
        source_path=path,
        content_digest="a" * 64,
        extension=".png",
        size_bytes=size,
        formal_locator=ObjectLocator(connection_id=1, bucket="media", key="image.png"),
    )
