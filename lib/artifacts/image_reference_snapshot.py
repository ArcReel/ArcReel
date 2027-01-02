"""Task-owned snapshots for provider-facing image references.

Formal visual provenance and the provider must consume the same immutable
content identity.  Local images are copied into a task-owned temporary
directory; confirmed remote formal objects are frozen by immutable content
identity, digest, ``ObjectLocator``, and a short-lived formal-object protection
reference without eagerly downloading bytes to disk.
"""

import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from lib.artifacts.visual_artifact_provenance import VisualReference
from lib.backends.image_errors import ImageCapabilityError
from lib.infra.async_thread import run_noninterruptible_async, run_noninterruptible_sync
from lib.material.formal_objects import release_freeze_reference
from lib.material.frozen_images import (
    FreezeProtectionSession,
    FrozenImageDescriptor,
    FrozenImageObservation,
    InitialImageObservation,
    active_freeze_protection_session,
    freeze_observed_image_sync,
    inspect_image_source_sync,
    verify_frozen_observation_unchanged_sync,
    warn_on_freeze_release_error,
)
from lib.material.work_files import find_remote_work_files, hold_work_file_leases


@dataclass(frozen=True, slots=True)
class FrozenImageReferences:
    """Provider inputs, provenance, and unified descriptors for frozen image references."""

    reference_images: list[object] | None
    visual_references: tuple[VisualReference, ...]
    _directory: Path | None
    source_paths: Mapping[str, Path] = field(default_factory=dict)
    descriptors: Mapping[Path, FrozenImageDescriptor] = field(default_factory=dict)
    _protection_session: FreezeProtectionSession | None = field(default=None, repr=False, compare=False)

    def cleanup(self) -> None:
        """Remove local snapshots and release any freeze protection references (sync, idempotent)."""
        if self._directory is not None:
            shutil.rmtree(self._directory, ignore_errors=True)
        if self._protection_session is not None:
            for descriptor in self.descriptors.values():
                if descriptor.freeze_ref is not None:
                    self._protection_session.release_sync(descriptor.freeze_ref)

    async def acleanup(self) -> None:
        """Remove local snapshots and release freeze protection references without blocking the event loop."""
        if self._directory is not None:
            await run_noninterruptible_sync(shutil.rmtree, self._directory, ignore_errors=True)
        for descriptor in self.descriptors.values():
            if descriptor.freeze_ref is None:
                continue
            if self._protection_session is not None:
                await run_noninterruptible_async(self._protection_session.release_ref(descriptor.freeze_ref))
            else:
                with warn_on_freeze_release_error(descriptor.freeze_ref):
                    await run_noninterruptible_async(release_freeze_reference(descriptor.freeze_ref))


def _paths_identify_same_file(source: Path, visual_path: Path) -> bool:
    if source.is_file() and visual_path.is_file():
        return source.resolve(strict=True) == visual_path.resolve(strict=True)
    return Path(os.path.abspath(source)) == Path(os.path.abspath(visual_path))


def freeze_image_references(
    reference_images: Sequence[object] | None,
    visual_references: Sequence[VisualReference],
    *,
    model: str | None = None,
) -> FrozenImageReferences:
    """Freeze aligned provider/provenance image inputs without eagerly downloading remote formal objects."""

    references = list(reference_images or ())
    visuals = tuple(visual_references)
    if len(references) != len(visuals):
        raise ValueError("provider image references and visual evidence must be aligned")
    if not references:
        return FrozenImageReferences(None, (), None)

    with hold_work_file_leases(_reference_path(reference) for reference in references):
        return _freeze_references(references, visuals, model)


def _freeze_references(
    references: Sequence[object], visuals: Sequence[VisualReference], model: str | None
) -> FrozenImageReferences:
    session = active_freeze_protection_session()
    source_list = [_reference_path(reference) for reference in references]
    remote_by_path = find_remote_work_files(source_list)
    initial_observations: list[tuple[object, VisualReference, InitialImageObservation]] = []
    missing: list[str] = []
    for index, (reference, visual, source) in enumerate(zip(references, visuals, source_list, strict=True), 1):
        try:
            if not _paths_identify_same_file(source, visual.path):
                raise ValueError("provider image reference and visual evidence identify different files")
            initial = inspect_image_source_sync(source, _remote_lookup=remote_by_path)
        except OSError:
            if model is None:
                raise
            missing.append(source.name or f"#{index}")
            continue
        initial_observations.append((reference, visual, initial))

    if missing:
        raise ImageCapabilityError("image_reference_images_unreadable", model=model, names=", ".join(missing))

    directory_holder: list[Path] = []
    observations: list[tuple[object, VisualReference, FrozenImageObservation]] = []

    def _ensure_dir() -> Path:
        if not directory_holder:
            directory_holder.append(Path(tempfile.mkdtemp(prefix="arcreel-image-references-")))
        return directory_holder[0]

    try:
        for index, (reference, visual, initial) in enumerate(initial_observations):
            obs = freeze_observed_image_sync(
                initial,
                local_target=lambda src, i=index: _ensure_dir() / f"{i:04d}-{src.name}",
                session=session,
            )
            observations.append((reference, visual, obs))

        remote_verify_paths = [
            obs.descriptor.source_path for _reference, _visual, obs in observations if obs.remote_identity is not None
        ]
        verified_remotes = find_remote_work_files(remote_verify_paths) if remote_verify_paths else None
        for _reference, _visual, obs in observations:
            verify_frozen_observation_unchanged_sync(obs, _remote_lookup=verified_remotes)
    except BaseException:
        if directory_holder:
            shutil.rmtree(directory_holder[0], ignore_errors=True)
        if session is not None:
            for _reference, _visual, obs in observations:
                if obs.descriptor.freeze_ref is not None:
                    session.release_sync(obs.descriptor.freeze_ref)
        raise

    directory = directory_holder[0] if directory_holder else None

    frozen_provider: list[object] = []
    source_paths: dict[str, Path] = {}
    descriptors: dict[Path, FrozenImageDescriptor] = {}
    frozen_visuals: list[VisualReference] = []
    for reference, visual, obs in observations:
        descriptor = obs.descriptor
        handle = descriptor.handle_path
        frozen_provider.append(_replace_reference_path(reference, handle))
        source_paths[str(handle)] = descriptor.source_path
        descriptors[handle] = descriptor
        frozen_visuals.append(
            VisualReference(
                path=handle,
                role=visual.role,
                logical_type=visual.logical_type,
                logical_id=visual.logical_id,
                kind=visual.kind,
                content_digest=descriptor.content_digest,
            )
        )
    return FrozenImageReferences(
        frozen_provider,
        tuple(frozen_visuals),
        directory,
        source_paths,
        descriptors,
        session,
    )


def _reference_path(reference: object) -> Path:
    raw_path = reference.get("image") if isinstance(reference, Mapping) else reference
    if not isinstance(raw_path, (str, Path)):
        raise TypeError("provider image reference must carry a filesystem path")
    return Path(raw_path)


def _replace_reference_path(reference: object, target: Path) -> object:
    if isinstance(reference, Mapping):
        projected = dict(reference)
        projected["image"] = target
        return projected
    return target


__all__ = ["FrozenImageReferences", "freeze_image_references"]
