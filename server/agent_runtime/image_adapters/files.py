"""Local files shared by subscription image turns."""

import contextlib
import hashlib
import logging
import shutil
from pathlib import Path

from PIL import Image

from lib.backends.image_backends.base import ImageCapabilityError, ImageGenerationRequest, ImageOutputFormatError

logger = logging.getLogger(__name__)
IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}


def stage_references(request: ImageGenerationRequest, workdir: Path, *, model: str) -> dict[str, str]:
    staged = {}
    for i, reference in enumerate(request.reference_images, 1):
        source = Path(reference.path)
        suffix = source.suffix.lower()
        target = (
            workdir
            / f"ref_{i:02d}{suffix if suffix in {'.png', '.webp', '.jpg', '.jpeg', '.gif', '.avif'} else '.png'}"
        )
        try:
            if not source.is_file():
                raise FileNotFoundError
            shutil.copyfile(source, target)
            with target.open("rb") as f:
                staged[str(target)] = hashlib.file_digest(f, "sha256").hexdigest()
        except OSError as exc:
            raise ImageCapabilityError("image_reference_images_unreadable", model=model, names=source.name) from exc
    return staged


def cleanup_paths(paths: set[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove a generated image", exc_info=True)
        with contextlib.suppress(OSError):
            path.parent.rmdir()


def verify_and_save_image(source: Path, target: Path, *, model: str) -> None:
    suffix = target.suffix.lower()
    target_format = IMAGE_FORMATS.get(suffix)
    if suffix and not target_format:
        raise ImageOutputFormatError(model=model, media_type="unknown")
    try:
        with Image.open(source) as image:
            image.verify()
        with Image.open(source) as image:
            image.load()
            if target_format and image.format != target_format:
                converted = image.convert("RGB") if target_format == "JPEG" else image.copy()
            else:
                converted = None
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageOutputFormatError(model=model, media_type="unknown") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    if converted is None:
        shutil.copyfile(source, target)
    else:
        converted.save(target, format=target_format)
