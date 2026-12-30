"""Project-local chat uploads. Only the server chooses filesystem names."""

import asyncio
import base64
import json
import re
import shutil
import time
from collections.abc import AsyncIterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import anyio
from pydantic import BaseModel, ConfigDict, Field

from lib.infra.json_io import atomic_write_json, load_json

MEDIA_LIMIT = 50 * 1024 * 1024
IMAGE_LIMIT = 3 * 1024 * 1024 // 2
_DIRECTORY = Path(".arcreel/attachments")
_EXTENSIONS = {
    "image/jpeg": {".jpg", ".jpeg"},
    "image/png": {".png"},
    "image/webp": {".webp"},
    "audio/mpeg": {".mp3"},
    "audio/mp4": {".mp4", ".m4a"},
    "audio/x-m4a": {".m4a"},
    "audio/aac": {".aac"},
    "audio/wav": {".wav"},
    "audio/x-wav": {".wav"},
    "audio/flac": {".flac"},
    "audio/ogg": {".ogg", ".oga", ".opus"},
    "audio/webm": {".webm"},
    "video/mp4": {".mp4", ".m4v"},
    "video/webm": {".webm"},
    "video/quicktime": {".mov"},
    "video/x-matroska": {".mkv"},
    "video/ogg": {".ogv", ".ogg"},
}


def media_reference(block: dict[str, Any]) -> str:
    fields = {key: block[key] for key in ("relative_path", "media_type", "size_bytes")}
    return f"Attached {block['type']} file: {json.dumps(fields, ensure_ascii=False)}"


class MediaAttachmentRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attachment_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class UploadTooLarge(ValueError):
    pass


class UnsupportedMedia(ValueError):
    pass


def _extension(name: str, media_type: str) -> str:
    if not name.isprintable() or len(name) > 255 or "/" in name or "\\" in name:
        raise ValueError("Invalid filename")
    suffix = Path(name).suffix.lower()
    if suffix not in _EXTENSIONS.get(media_type, set()):
        raise UnsupportedMedia
    return suffix


def _safe(path: Path) -> Path:
    if path.resolve() != path:
        raise ValueError("Invalid attachment path")
    return path


def _begin_upload(root: Path, attachment_id: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for folder in root.iterdir():
        if not re.fullmatch(r"[a-f0-9]{32}(?:\.part)?", folder.name) or folder.is_symlink():
            continue
        try:
            if folder.suffix == ".part":
                if now - folder.stat().st_mtime < 3600:
                    continue
            else:
                pending = folder / "pending"
                if now - pending.stat().st_mtime < 86400:
                    continue
                pending.rename(folder / "expired")
            shutil.rmtree(folder)
        except OSError:
            continue
    part = root / f"{attachment_id}.part"
    part.mkdir()
    return part


@dataclass
class AttachmentBatch:
    session_id: str | None
    blocks: list[dict[str, Any]] = field(default_factory=list)
    reserved: list[Path] = field(default_factory=list)
    entry: dict[str, Any] | None = None

    def finish(self, accepted: bool) -> None:
        for folder in self.reserved:
            if not accepted:
                (folder / "reserved").rename(folder / "pending")
            else:
                metadata = _safe(folder / "metadata.json")
                atomic_write_json(metadata, {**load_json(metadata), "session_id": self.session_id})
                try:
                    (folder / "reserved").rename(folder / "attached")
                except FileNotFoundError:
                    if not (folder / "attached").exists():
                        raise


class AttachmentStore:
    def __init__(self, project: Path):
        self.project = project.resolve()
        self.root = _safe(self.project / _DIRECTORY)

    async def upload(
        self, name: str, media_type: str, session_id: str | None, chunks: AsyncIterable[bytes]
    ) -> dict[str, Any]:
        suffix = _extension(name, media_type)
        limit = IMAGE_LIMIT if media_type.startswith("image/") else MEDIA_LIMIT
        ref = MediaAttachmentRef(attachment_id=uuid4().hex)
        part = await asyncio.to_thread(_begin_upload, self.root, ref.attachment_id)
        try:
            size = 0
            async with await anyio.open_file(part / f"media{suffix}", "xb") as stream:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > limit:
                        raise UploadTooLarge
                    await stream.write(chunk)
            if not size:
                raise ValueError("Empty upload")
            await asyncio.to_thread(self._publish, part, ref, name, media_type, session_id)
        finally:
            await asyncio.to_thread(shutil.rmtree, part, ignore_errors=True)
        return await asyncio.to_thread(self.describe, ref)

    def _publish(self, part: Path, ref: MediaAttachmentRef, name: str, media_type: str, session_id: str | None) -> None:
        atomic_write_json(part / "metadata.json", {"name": name, "media_type": media_type, "session_id": session_id})
        (part / "pending").touch()
        part.rename(self.root / ref.attachment_id)

    def describe(self, ref: MediaAttachmentRef) -> dict[str, Any]:
        folder = self.root / ref.attachment_id
        info = load_json(_safe(folder / "metadata.json"))
        name, media_type = info["name"], info["media_type"]
        path = _safe(folder / ("media" + _extension(name, media_type)))
        size = path.stat().st_size
        if not path.is_file() or size > MEDIA_LIMIT:
            raise ValueError("Invalid media file")
        return {
            "attachment_id": ref.attachment_id,
            "kind": media_type.partition("/")[0],
            "media_type": media_type,
            "name": name,
            "size_bytes": size,
            "relative_path": path.relative_to(self.project).as_posix(),
            "url": f"/api/v1/projects/{quote(self.project.name, safe='')}/assistant/attachments/{ref.attachment_id}",
        }

    def restore_accepted(self, session_id: str, attachment_ids: set[str]) -> None:
        """Repair pending uploads referenced by the persisted message, never by the retry body."""
        for attachment_id in attachment_ids:
            if not re.fullmatch(r"[a-f0-9]{32}", attachment_id):
                continue
            folder = _safe(self.root / attachment_id)
            try:
                (folder / "pending").rename(folder / "reserved")
            except FileNotFoundError:
                if not (folder / "reserved").exists():
                    continue
            AttachmentBatch(session_id, reserved=[folder]).finish(True)

    def reserve(self, refs: list[MediaAttachmentRef], batch: AttachmentBatch, inherited: set[str]) -> None:
        session_id = batch.session_id
        for ref in refs:
            folder = self.root / ref.attachment_id
            item = self.describe(ref)
            owner = load_json(_safe(folder / "metadata.json"))["session_id"]
            if (folder / "pending").exists():
                if owner is not None and owner != session_id:
                    raise ValueError("Attachment belongs to another session")
                (folder / "pending").rename(folder / "reserved")
                batch.reserved.append(folder)
            elif (
                not (folder / "attached").exists()
                or not session_id
                or (owner != session_id and ref.attachment_id not in inherited)
            ):
                raise ValueError("Attachment unavailable")
            kind = item.pop("kind")
            if kind == "image":
                if item["size_bytes"] > IMAGE_LIMIT:
                    raise UploadTooLarge
                data = base64.b64encode((self.project / item["relative_path"]).read_bytes()).decode("ascii")
                batch.blocks.append(
                    {"type": kind, "source": {"type": "base64", "data": data, "media_type": item["media_type"]}}
                )
            else:
                batch.blocks.append({"type": kind, **item})
