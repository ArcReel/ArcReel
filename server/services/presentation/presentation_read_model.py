"""Project/version adapter for the unified speech presentation read model."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
    observe_registered_artifact,
)
from lib.artifacts.artifact_version_provenance import (
    is_uploaded_video_version,
    parse_typed_media_version_target,
    uploaded_video_version_basis,
)
from lib.artifacts.version_manager import UnmanagedSnapshotPathError, VersionManager
from lib.artifacts.version_media import version_media
from lib.generation.generation_admission import generation_admission_lock, generation_admission_locks_batch
from lib.infra.async_thread import run_sync_transaction
from lib.infra.content_digest import prefixed, prefixed_sha256_file, unprefixed
from lib.infra.json_io import atomic_write_bytes, serialize_json_bytes
from lib.infra.path_safety import safe_join
from lib.infra.project_write_journal import active_journal, track_write
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import resource_relative_path
from lib.project.video_unit_owner import resolve_video_unit_owner
from lib.script.script_editor import resolve_items
from lib.speech.narration_delivery import (
    POST_PRODUCTION,
    USE_TTS,
    build_narration_audio_basis,
)
from lib.speech.speech_artifact_provenance import RenditionVariant, SelectedMediaEvidence
from lib.speech.speech_composition import SpeechMode, SpeechPreparation, admit_script_unit
from lib.speech.speech_presentation import (
    MediaCurrency,
    MediaSelection,
    PresentationMedia,
    SpeechPresentation,
    materialize_speech_presentation,
    presentation_artifact_paths,
)
from server.services.currency.artifact_version_restore import (
    TypedMediaRestoreTarget,
)
from server.services.currency.video_artifact_currency import build_current_video_artifact_basis

DurationProbe = Callable[[Path], Awaitable[float | None]]
ContentDigest = Callable[[Path], str]

_BATCH_LOCK_CHUNK_SIZE = 64
"""单批并发持有准入锁的上限，既减少线程切换，也避免大集数触及文件描述符上限。"""


class PresentationUnavailableError(ValueError):
    """Selected media cannot safely form a presentation."""

    def __init__(self, message: str, *, resource_id: str | None = None) -> None:
        super().__init__(message)
        self.resource_id = resource_id


class _PresentationSelectionChanged(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class MaterializedPresentation:
    """Project coordinates plus the transport-neutral presentation value."""

    episode: int
    resource_type: str
    script_file: str
    presentation: SpeechPresentation
    subtitle_artifact_path: str | None
    presentation_artifact_path: str | None

    @property
    def persisted(self) -> bool:
        return self.presentation_artifact_path is not None

    def to_dict(self) -> dict[str, object]:
        return {
            "episode": self.episode,
            "resource_type": self.resource_type,
            "script_file": self.script_file,
            "subtitle_artifact_path": self.subtitle_artifact_path,
            "presentation_artifact_path": self.presentation_artifact_path,
            "persisted": self.persisted,
            **self.presentation.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class MaterializedEpisode:
    """Presentations plus the canonical project snapshot that shaped them."""

    project_snapshot: Mapping[str, Any]
    presentations: tuple[MaterializedPresentation, ...]


@dataclass(frozen=True, slots=True)
class _SelectedVersion:
    record: Mapping[str, Any]
    target: TypedMediaRestoreTarget | None
    path: Path
    relative_path: str
    version: int
    selection: MediaSelection


@dataclass(frozen=True, slots=True)
class _EpisodeSnapshot:
    project: dict[str, Any]
    episode: int
    script_file: str
    script: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _PreparedUnitInputs:
    resource_id: str
    variant: RenditionVariant
    preparation: SpeechPreparation
    provider_audio_enabled: bool
    selected_video: _SelectedVersion
    video_currency: MediaCurrency
    video_content_digest: str | None
    selected_audio: _SelectedVersion | None
    audio_currency: MediaCurrency | None
    audio_content_digest: str | None


@dataclass(frozen=True, slots=True)
class _PreparedUnitResult:
    resource_id: str
    result: MaterializedPresentation
    selected_video: _SelectedVersion
    selected_audio: _SelectedVersion | None


@dataclass(frozen=True, slots=True)
class _ChunkPrepareOutput:
    ready: tuple[_PreparedUnitResult, ...]
    pending: tuple[_PreparedUnitInputs, ...]


class PresentationReadModelService:
    """Materialize current or historical presentations through one project seam."""

    def __init__(
        self,
        project_manager: ProjectManager,
        *,
        duration_probe: DurationProbe | None = None,
        content_digest: ContentDigest = prefixed_sha256_file,
    ) -> None:
        self._project_manager = project_manager
        self._duration_probe = duration_probe
        self._content_digest = content_digest

    async def materialize_unit(
        self,
        *,
        project_name: str,
        resource_type: str,
        resource_id: str,
        variant: RenditionVariant,
        video_version: int | None = None,
        audio_version: int | None = None,
    ) -> MaterializedPresentation:
        for attempt in range(2):
            async with generation_admission_lock(
                project_name=project_name,
                resource_id=resource_id,
            ):
                try:
                    return await self._materialize_unit_once(
                        project_name=project_name,
                        resource_type=resource_type,
                        resource_id=resource_id,
                        variant=variant,
                        video_version=video_version,
                        audio_version=audio_version,
                    )
                except _PresentationSelectionChanged:
                    if attempt > 0:
                        raise PresentationUnavailableError(
                            "media selection kept changing while the presentation was materialized"
                        ) from None
        raise AssertionError("presentation selection retry loop did not return")

    async def _materialize_unit_once(
        self,
        *,
        project_name: str,
        resource_type: str,
        resource_id: str,
        variant: RenditionVariant,
        video_version: int | None = None,
        audio_version: int | None = None,
        episode_snapshot: _EpisodeSnapshot | None = None,
    ) -> MaterializedPresentation:
        if resource_type not in {"videos", "reference_videos"}:
            raise PresentationUnavailableError(f"unsupported presentation resource type: {resource_type!r}")
        if variant not in {POST_PRODUCTION, USE_TTS}:
            raise PresentationUnavailableError(f"unsupported rendition variant: {variant!r}")
        if variant == POST_PRODUCTION and audio_version is not None:
            raise PresentationUnavailableError("post_production cannot select a narration-audio version")

        project_path = await asyncio.to_thread(self._project_manager.get_project_path, project_name)
        project, versions, selected_video, video_content_digest = await asyncio.to_thread(
            self._load_video_selection,
            project_name=project_name,
            project_path=project_path,
            resource_type=resource_type,
            resource_id=resource_id,
            version=video_version,
            project_snapshot=episode_snapshot.project if episode_snapshot is not None else None,
        )
        if selected_video.target is None:
            raise AssertionError("missing resolved video target")
        if episode_snapshot is not None:
            if selected_video.target.episode != episode_snapshot.episode:
                raise PresentationUnavailableError("selected video belongs to a different episode")
            script_file = episode_snapshot.script_file
            script = episode_snapshot.script
        else:
            script_file = self._current_episode_script(project, selected_video.target.episode)
            script = await run_sync_transaction(self._project_manager.load_script, project_name, script_file)
        item, kind = self._find_item(script, resource_id)
        admission = admit_script_unit(kind, item)
        if not admission.allowed or admission.mode is None:
            raise PresentationUnavailableError(f"unit speech is not presentable: {resource_id}")
        if variant == USE_TTS and admission.mode is not SpeechMode.NARRATOR_VOICEOVER:
            raise PresentationUnavailableError("use_tts presentation requires narrator voiceover")

        video_currency = await asyncio.to_thread(
            self._video_currency,
            project_path=project_path,
            project=project,
            script=script,
            resource_type=resource_type,
            resource_id=resource_id,
            record=selected_video.record,
            basis=selected_video.target.basis,
        )
        provider_audio_enabled = (
            True
            if is_uploaded_video_version(resource_type, selected_video.record)
            else selected_video.record.get("execution_generate_audio")
        )
        if not isinstance(provider_audio_enabled, bool):
            raise PresentationUnavailableError("video version does not record its provider-audio setting")
        video_media = await self._materialize_media(
            selected_video,
            basis=selected_video.target.basis,
            currency=video_currency,
            video=True,
            content_digest=video_content_digest,
        )

        selected_audio: _SelectedVersion | None = None
        audio_media: PresentationMedia | None = None
        if variant == USE_TTS:
            selected_audio = await asyncio.to_thread(
                self._load_selection,
                project_path=project_path,
                versions=versions,
                resource_type="audio",
                resource_id=resource_id,
                version=audio_version,
            )
            if selected_audio.target is None:
                raise PresentationUnavailableError("narration audio lacks typed presentation provenance")
            if selected_audio.target.episode != selected_video.target.episode:
                raise PresentationUnavailableError("video and narration audio belong to different episodes")
            audio_currency = self._audio_currency(
                preparation=admission.preparation,
                basis=selected_audio.target.basis,
            )
            audio_content_digest = await asyncio.to_thread(
                self._require_current_manifest_selection,
                project_path=project_path,
                resource_type="audio",
                resource_id=resource_id,
                selected=selected_audio,
            )
            audio_media = await self._materialize_media(
                selected_audio,
                basis=selected_audio.target.basis,
                currency=audio_currency,
                video=False,
                content_digest=audio_content_digest,
            )

        try:
            presentation = materialize_speech_presentation(
                admission.preparation,
                variant=variant,
                video=video_media,
                narration_audio=audio_media,
                provider_audio_enabled=provider_audio_enabled,
            )
        except (TypeError, ValueError) as exc:
            raise PresentationUnavailableError("selected media cannot form the requested presentation") from exc
        result = MaterializedPresentation(
            episode=selected_video.target.episode,
            resource_type=resource_type,
            script_file=script_file,
            presentation=presentation,
            subtitle_artifact_path=None,
            presentation_artifact_path=None,
        )
        if presentation.selection == "current":
            result = await run_sync_transaction(
                self._persist_current,
                project_name=project_name,
                project_path=project_path,
                versions=versions,
                resource_id=resource_id,
                result=result,
                project_snapshot=project,
                script_snapshot=script,
                selected_video=selected_video,
                selected_audio=selected_audio,
            )
        return result

    async def materialize_episode(
        self,
        *,
        project_name: str,
        episode: int,
        variant: RenditionVariant,
    ) -> MaterializedEpisode:
        """Materialize every selected video in canonical script order.

        The requested rendition applies to narrator units. Character and silent
        units have no narrator TTS and therefore retain their post-production
        presentation while preserving the provider track. All units share one
        project/script snapshot; a concurrent canonical edit restarts the batch.
        """

        return await self.materialize_episode_units(
            project_name=project_name,
            episode=episode,
            variant=variant,
        )

    async def materialize_episode_units(
        self,
        *,
        project_name: str,
        episode: int,
        variant: RenditionVariant,
        select_units: Callable[[str, Mapping[str, dict[str, Any]]], Sequence[str]] | None = None,
    ) -> MaterializedEpisode:
        """Materialize selected units of one episode using one snapshot and batched I/O.

        When ``select_units`` is omitted, every unit in canonical script order
        with a current video version is materialized. When provided, every
        returned unit id is required and missing/invalid units raise
        :class:`PresentationUnavailableError` carrying ``resource_id``.
        """

        if variant not in {POST_PRODUCTION, USE_TTS}:
            raise PresentationUnavailableError(f"unsupported rendition variant: {variant!r}")
        for attempt in range(2):
            try:
                snapshot = await asyncio.to_thread(self._load_episode_snapshot, project_name, episode)
                return await self._materialize_episode_once(
                    project_name=project_name,
                    variant=variant,
                    snapshot=snapshot,
                    select_units=select_units,
                )
            except _PresentationSelectionChanged:
                if attempt > 0:
                    raise PresentationUnavailableError(
                        "canonical episode snapshot kept changing while presentations were materialized"
                    ) from None
        raise AssertionError("episode presentation retry loop did not return")

    async def _materialize_episode_once(
        self,
        *,
        project_name: str,
        variant: RenditionVariant,
        snapshot: _EpisodeSnapshot,
        select_units: Callable[[str, Mapping[str, dict[str, Any]]], Sequence[str]] | None = None,
    ) -> MaterializedEpisode:
        items, id_field, kind = resolve_items(snapshot.script)
        resource_type = "reference_videos" if kind == "video_units" else "videos"
        ordered_items: list[tuple[int, str, dict[str, Any]]] = []
        items_by_id: dict[str, tuple[int, dict[str, Any]]] = {}
        raw_items_map: dict[str, dict[str, Any]] = {}
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            resource_id = item.get(id_field)
            if not isinstance(resource_id, str) or not resource_id:
                continue
            ordered_items.append((index, resource_id, item))
            items_by_id[resource_id] = (index, item)
            raw_items_map[resource_id] = item

        project_path = await asyncio.to_thread(self._project_manager.get_project_path, project_name)
        versions = VersionManager(project_path)

        if select_units is None:
            candidate_ids = [resource_id for _, resource_id, _ in ordered_items]
            current_video_records = await asyncio.to_thread(
                versions.get_current_records_bulk,
                [(resource_type, resource_id) for resource_id in candidate_ids],
            )
            work_items = [entry for entry in ordered_items if (resource_type, entry[1]) in current_video_records]
        else:
            selected_ids = list(dict.fromkeys(select_units(kind, raw_items_map)))
            work_items = []
            for resource_id in selected_ids:
                indexed = items_by_id.get(resource_id)
                if indexed is None:
                    raise PresentationUnavailableError(
                        f"script unit is unavailable: {resource_id}",
                        resource_id=resource_id,
                    )
                work_items.append((indexed[0], resource_id, indexed[1]))

        if not work_items:
            await asyncio.to_thread(self._require_episode_snapshot_unchanged, project_name, snapshot)
            return MaterializedEpisode(project_snapshot=snapshot.project, presentations=())

        results: list[MaterializedPresentation] = []
        chunk_count = 0
        for offset in range(0, len(work_items), _BATCH_LOCK_CHUNK_SIZE):
            chunk = work_items[offset : offset + _BATCH_LOCK_CHUNK_SIZE]
            chunk_count += 1
            chunk_ids = [resource_id for _, resource_id, _ in chunk]
            async with generation_admission_locks_batch(
                project_name=project_name,
                resource_ids=chunk_ids,
            ):
                if self._duration_probe is None:
                    committed_chunk = await run_sync_transaction(
                        self._materialize_batch_chunk_sync,
                        project_name=project_name,
                        project_path=project_path,
                        versions=versions,
                        snapshot=snapshot,
                        resource_type=resource_type,
                        kind=kind,
                        variant=variant,
                        chunk=chunk,
                    )
                else:
                    prepared = await asyncio.to_thread(
                        self._prepare_batch_chunk,
                        project_name=project_name,
                        project_path=project_path,
                        versions=versions,
                        snapshot=snapshot,
                        resource_type=resource_type,
                        kind=kind,
                        variant=variant,
                        chunk=chunk,
                    )
                    built = [
                        await self._finish_prepared_unit_async(
                            snapshot=snapshot,
                            resource_type=resource_type,
                            item_input=item_input,
                        )
                        for item_input in prepared.pending
                    ]
                    committed_chunk = await run_sync_transaction(
                        self._persist_current_batch,
                        project_name=project_name,
                        project_path=project_path,
                        versions=versions,
                        snapshot=snapshot,
                        resource_type=resource_type,
                        units=tuple(built),
                    )
                results.extend(committed_chunk)
        if chunk_count > 1:
            await asyncio.to_thread(self._require_episode_snapshot_unchanged, project_name, snapshot)
        return MaterializedEpisode(
            project_snapshot=snapshot.project,
            presentations=tuple(results),
        )

    def _materialize_batch_chunk_sync(
        self,
        *,
        project_name: str,
        project_path: Path,
        versions: VersionManager,
        snapshot: _EpisodeSnapshot,
        resource_type: str,
        kind: str,
        variant: RenditionVariant,
        chunk: Sequence[tuple[int, str, dict[str, Any]]],
    ) -> list[MaterializedPresentation]:
        """在单次锁内快照下完成本批单元的校验、物化与落盘，避免无异步探针时重复解析与重复验盘。"""
        with self._project_manager.locked_project_script_snapshot(
            project_name,
            snapshot.script_file,
        ) as (current_project, current_script):
            if current_project != snapshot.project or current_script != snapshot.script:
                raise _PresentationSelectionChanged
            adapter = ProjectArtifactManifestAdapter(project_path)
            with versions.locked_version_batch(), versions.sqlite.read_session(), adapter.batch_inspect():
                manifest_entries = adapter.read_snapshot().entries
                prepared = self._prepare_batch_chunk_loaded(
                    project_name=project_name,
                    project_path=project_path,
                    versions=versions,
                    adapter=adapter,
                    manifest_entries=manifest_entries,
                    snapshot=snapshot,
                    resource_type=resource_type,
                    kind=kind,
                    variant=variant,
                    chunk=chunk,
                )
                return self._persist_batch_under_locks(
                    project_path=project_path,
                    adapter=adapter,
                    manifest_entries=manifest_entries,
                    units=prepared.ready,
                )

    def _prepare_batch_chunk(
        self,
        *,
        project_name: str,
        project_path: Path,
        versions: VersionManager,
        snapshot: _EpisodeSnapshot,
        resource_type: str,
        kind: str,
        variant: RenditionVariant,
        chunk: Sequence[tuple[int, str, dict[str, Any]]],
    ) -> _ChunkPrepareOutput:
        adapter = ProjectArtifactManifestAdapter(project_path)
        with versions.sqlite.read_session(), adapter.batch_inspect():
            manifest_entries = adapter.read_snapshot().entries
            return self._prepare_batch_chunk_loaded(
                project_name=project_name,
                project_path=project_path,
                versions=versions,
                adapter=adapter,
                manifest_entries=manifest_entries,
                snapshot=snapshot,
                resource_type=resource_type,
                kind=kind,
                variant=variant,
                chunk=chunk,
            )

    def _prepare_batch_chunk_loaded(
        self,
        *,
        project_name: str,
        project_path: Path,
        versions: VersionManager,
        adapter: ProjectArtifactManifestAdapter,
        manifest_entries: Mapping[ArtifactKey, ArtifactManifestEntry],
        snapshot: _EpisodeSnapshot,
        resource_type: str,
        kind: str,
        variant: RenditionVariant,
        chunk: Sequence[tuple[int, str, dict[str, Any]]],
    ) -> _ChunkPrepareOutput:
        keys: list[tuple[str, str]] = [(resource_type, resource_id) for _, resource_id, _ in chunk]
        if variant == USE_TTS:
            keys.extend(("audio", resource_id) for _, resource_id, _ in chunk)

        ready: list[_PreparedUnitResult] = []
        pending: list[_PreparedUnitInputs] = []
        current_records = versions.get_current_records_bulk(keys)
        for item_index, resource_id, item in chunk:
            admission = admit_script_unit(kind, item)
            audio_record = current_records.get(("audio", resource_id)) if variant == USE_TTS else None
            effective_variant: RenditionVariant = (
                USE_TTS
                if variant == USE_TTS and admission.mode is SpeechMode.NARRATOR_VOICEOVER and audio_record is not None
                else POST_PRODUCTION
            )
            video_record = current_records.get((resource_type, resource_id))
            selected_video = self._selection_from_record(
                project_path=project_path,
                resource_type=resource_type,
                resource_id=resource_id,
                record=video_record,
                selection="current",
            )
            snapshot_digest: str | None = None
            if selected_video.target is None:
                try:
                    owner_episode, owner_script_file = resolve_video_unit_owner(
                        self._project_manager,
                        project_name=project_name,
                        project=snapshot.project,
                        resource_type=resource_type,
                        resource_id=resource_id,
                    )
                    snapshot_digest = self._content_digest(selected_video.path)
                    basis = ArtifactBasisDescriptor.from_basis(
                        uploaded_video_version_basis(selected_video.record, snapshot_digest=unprefixed(snapshot_digest))
                    )
                except (ValueError, OSError) as exc:
                    raise PresentationUnavailableError(str(exc), resource_id=resource_id) from exc
                selected_video = replace(
                    selected_video,
                    target=TypedMediaRestoreTarget(owner_episode, owner_script_file, basis, None),
                )
            if selected_video.target is None:
                raise AssertionError("missing resolved video target")
            video_content_digest = self._require_current_manifest_selection(
                project_path=project_path,
                resource_type=resource_type,
                resource_id=resource_id,
                selected=selected_video,
                snapshot_digest=snapshot_digest,
                adapter=adapter,
                manifest_entries=manifest_entries,
            )
            if selected_video.target.episode != snapshot.episode:
                raise PresentationUnavailableError(
                    "selected video belongs to a different episode",
                    resource_id=resource_id,
                )
            if not admission.allowed or admission.mode is None:
                raise PresentationUnavailableError(
                    f"unit speech is not presentable: {resource_id}",
                    resource_id=resource_id,
                )
            if effective_variant == USE_TTS and admission.mode is not SpeechMode.NARRATOR_VOICEOVER:
                raise PresentationUnavailableError(
                    "use_tts presentation requires narrator voiceover",
                    resource_id=resource_id,
                )
            video_currency = self._video_currency(
                project_path=project_path,
                project=snapshot.project,
                script=snapshot.script,
                resource_type=resource_type,
                resource_id=resource_id,
                record=selected_video.record,
                basis=selected_video.target.basis,
                item_index=item_index,
            )
            provider_audio_enabled = (
                True
                if is_uploaded_video_version(resource_type, selected_video.record)
                else selected_video.record.get("execution_generate_audio")
            )
            if not isinstance(provider_audio_enabled, bool):
                raise PresentationUnavailableError(
                    "video version does not record its provider-audio setting",
                    resource_id=resource_id,
                )

            selected_audio: _SelectedVersion | None = None
            audio_currency: MediaCurrency | None = None
            audio_content_digest: str | None = None
            if effective_variant == USE_TTS:
                selected_audio = self._selection_from_record(
                    project_path=project_path,
                    resource_type="audio",
                    resource_id=resource_id,
                    record=audio_record,
                    selection="current",
                )
                if selected_audio.target is None:
                    raise PresentationUnavailableError(
                        "narration audio lacks typed presentation provenance",
                        resource_id=resource_id,
                    )
                if selected_audio.target.episode != selected_video.target.episode:
                    raise PresentationUnavailableError(
                        "video and narration audio belong to different episodes",
                        resource_id=resource_id,
                    )
                audio_currency = self._audio_currency(
                    preparation=admission.preparation,
                    basis=selected_audio.target.basis,
                )
                audio_content_digest = self._require_current_manifest_selection(
                    project_path=project_path,
                    resource_type="audio",
                    resource_id=resource_id,
                    selected=selected_audio,
                    adapter=adapter,
                    manifest_entries=manifest_entries,
                )

            prepared_input = _PreparedUnitInputs(
                resource_id=resource_id,
                variant=effective_variant,
                preparation=admission.preparation,
                provider_audio_enabled=provider_audio_enabled,
                selected_video=selected_video,
                video_currency=video_currency,
                video_content_digest=video_content_digest,
                selected_audio=selected_audio,
                audio_currency=audio_currency,
                audio_content_digest=audio_content_digest,
            )
            if self._duration_probe is None:
                ready.append(
                    self._finish_prepared_unit_sync(
                        snapshot=snapshot,
                        resource_type=resource_type,
                        item_input=prepared_input,
                    )
                )
            else:
                pending.append(prepared_input)
        return _ChunkPrepareOutput(ready=tuple(ready), pending=tuple(pending))

    def _finish_prepared_unit_sync(
        self,
        *,
        snapshot: _EpisodeSnapshot,
        resource_type: str,
        item_input: _PreparedUnitInputs,
    ) -> _PreparedUnitResult:
        selected_video = item_input.selected_video
        assert selected_video.target is not None
        video_media = self._build_media_sync(
            selected_video,
            resource_id=item_input.resource_id,
            basis=selected_video.target.basis,
            currency=item_input.video_currency,
            video=True,
            content_digest=item_input.video_content_digest,
        )
        audio_media: PresentationMedia | None = None
        if item_input.selected_audio is not None:
            assert item_input.selected_audio.target is not None
            assert item_input.audio_currency is not None
            audio_media = self._build_media_sync(
                item_input.selected_audio,
                resource_id=item_input.resource_id,
                basis=item_input.selected_audio.target.basis,
                currency=item_input.audio_currency,
                video=False,
                content_digest=item_input.audio_content_digest,
            )
        return self._assemble_prepared_result(
            snapshot=snapshot,
            resource_type=resource_type,
            item_input=item_input,
            video_media=video_media,
            audio_media=audio_media,
        )

    async def _finish_prepared_unit_async(
        self,
        *,
        snapshot: _EpisodeSnapshot,
        resource_type: str,
        item_input: _PreparedUnitInputs,
    ) -> _PreparedUnitResult:
        selected_video = item_input.selected_video
        assert selected_video.target is not None
        video_media = await self._materialize_media(
            selected_video,
            resource_id=item_input.resource_id,
            basis=selected_video.target.basis,
            currency=item_input.video_currency,
            video=True,
            content_digest=item_input.video_content_digest,
        )
        audio_media: PresentationMedia | None = None
        if item_input.selected_audio is not None:
            assert item_input.selected_audio.target is not None
            assert item_input.audio_currency is not None
            audio_media = await self._materialize_media(
                item_input.selected_audio,
                resource_id=item_input.resource_id,
                basis=item_input.selected_audio.target.basis,
                currency=item_input.audio_currency,
                video=False,
                content_digest=item_input.audio_content_digest,
            )
        return self._assemble_prepared_result(
            snapshot=snapshot,
            resource_type=resource_type,
            item_input=item_input,
            video_media=video_media,
            audio_media=audio_media,
        )

    @staticmethod
    def _assemble_prepared_result(
        *,
        snapshot: _EpisodeSnapshot,
        resource_type: str,
        item_input: _PreparedUnitInputs,
        video_media: PresentationMedia,
        audio_media: PresentationMedia | None,
    ) -> _PreparedUnitResult:
        assert item_input.selected_video.target is not None
        try:
            presentation = materialize_speech_presentation(
                item_input.preparation,
                variant=item_input.variant,
                video=video_media,
                narration_audio=audio_media,
                provider_audio_enabled=item_input.provider_audio_enabled,
            )
        except (TypeError, ValueError) as exc:
            raise PresentationUnavailableError(
                "selected media cannot form the requested presentation",
                resource_id=item_input.resource_id,
            ) from exc
        result = MaterializedPresentation(
            episode=item_input.selected_video.target.episode,
            resource_type=resource_type,
            script_file=snapshot.script_file,
            presentation=presentation,
            subtitle_artifact_path=None,
            presentation_artifact_path=None,
        )
        return _PreparedUnitResult(
            resource_id=item_input.resource_id,
            result=result,
            selected_video=item_input.selected_video,
            selected_audio=item_input.selected_audio,
        )

    def _load_episode_snapshot(self, project_name: str, episode: int) -> _EpisodeSnapshot:
        candidate = self._project_manager.load_project(project_name)
        script_file = self._current_episode_script(candidate, episode)
        with self._project_manager.locked_project_script_snapshot(project_name, script_file) as (project, script):
            if self._current_episode_script(project, episode) != script_file:
                raise _PresentationSelectionChanged
            return _EpisodeSnapshot(
                project=project,
                episode=episode,
                script_file=script_file,
                script=script,
            )

    def _require_episode_snapshot_unchanged(self, project_name: str, snapshot: _EpisodeSnapshot) -> None:
        with self._project_manager.locked_project_script_snapshot(project_name, snapshot.script_file) as (
            project,
            script,
        ):
            if (
                self._current_episode_script(project, snapshot.episode) != snapshot.script_file
                or project != snapshot.project
                or script != snapshot.script
            ):
                raise _PresentationSelectionChanged

    def _load_video_selection(
        self,
        *,
        project_name: str,
        project_path: Path,
        resource_type: str,
        resource_id: str,
        version: int | None,
        project_snapshot: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], VersionManager, _SelectedVersion, str | None]:
        project = project_snapshot if project_snapshot is not None else self._project_manager.load_project(project_name)
        versions = VersionManager(project_path)
        selected = self._load_selection(
            project_path=project_path,
            versions=versions,
            resource_type=resource_type,
            resource_id=resource_id,
            version=version,
        )
        snapshot_digest = None
        if selected.target is None:
            try:
                episode, script_file = resolve_video_unit_owner(
                    self._project_manager,
                    project_name=project_name,
                    project=project,
                    resource_type=resource_type,
                    resource_id=resource_id,
                )
                snapshot_digest = self._content_digest(selected.path)
                basis = ArtifactBasisDescriptor.from_basis(
                    uploaded_video_version_basis(selected.record, snapshot_digest=unprefixed(snapshot_digest))
                )
            except (ValueError, OSError) as exc:
                raise PresentationUnavailableError(str(exc)) from exc
            selected = replace(selected, target=TypedMediaRestoreTarget(episode, script_file, basis, None))
        content_digest = self._require_current_manifest_selection(
            project_path=project_path,
            resource_type=resource_type,
            resource_id=resource_id,
            selected=selected,
            snapshot_digest=snapshot_digest,
        )
        return project, versions, selected, content_digest

    @staticmethod
    def _selection_from_record(
        *,
        project_path: Path,
        resource_type: str,
        resource_id: str,
        record: Mapping[str, Any] | None,
        selection: MediaSelection,
    ) -> _SelectedVersion:
        if record is None:
            raise PresentationUnavailableError(
                f"media version is unavailable: {resource_type}/{resource_id}",
                resource_id=resource_id,
            )
        try:
            target = _presentation_restore_target(resource_type, record)
        except (TypeError, ValueError) as exc:
            raise PresentationUnavailableError(
                "media version lacks typed presentation provenance",
                resource_id=resource_id,
            ) from exc
        raw_path = record.get("file")
        raw_version = record.get("version")
        if not isinstance(raw_path, str) or type(raw_version) is not int or raw_version <= 0:
            raise PresentationUnavailableError(
                "media version record has an invalid file identity",
                resource_id=resource_id,
            )
        try:
            path = VersionManager.resolve_snapshot_path(project_path, resource_type, raw_path)
        except UnmanagedSnapshotPathError as exc:
            raise PresentationUnavailableError(
                "media version record has an invalid file identity",
                resource_id=resource_id,
            ) from exc
        if not path.is_file():
            raise PresentationUnavailableError(
                "selected media file is unavailable",
                resource_id=resource_id,
            )
        return _SelectedVersion(
            record=record,
            target=target,
            path=path,
            relative_path=raw_path,
            version=raw_version,
            selection=selection,
        )

    @classmethod
    def _load_selection(
        cls,
        *,
        project_path: Path,
        versions: VersionManager,
        resource_type: str,
        resource_id: str,
        version: int | None,
    ) -> _SelectedVersion:
        info = versions.get_versions(resource_type, resource_id)
        records = info.get("versions")
        candidates = records if isinstance(records, list) else []
        selected_record = next(
            (
                record
                for record in candidates
                if isinstance(record, Mapping)
                and (record.get("version") == version if version is not None else record.get("is_current") is True)
            ),
            None,
        )
        selection: MediaSelection = (
            "current"
            if isinstance(selected_record, Mapping) and selected_record.get("is_current") is True
            else "history"
        )
        return cls._selection_from_record(
            project_path=project_path,
            resource_type=resource_type,
            resource_id=resource_id,
            record=selected_record,
            selection=selection,
        )

    def _require_current_manifest_selection(
        self,
        *,
        project_path: Path,
        resource_type: str,
        resource_id: str,
        selected: _SelectedVersion,
        snapshot_digest: str | None = None,
        adapter: ProjectArtifactManifestAdapter | None = None,
        manifest_entries: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None,
    ) -> str | None:
        if selected.selection != "current" or selected.target is None:
            return snapshot_digest
        if self._content_digest is prefixed_sha256_file:
            artifact_path = resource_relative_path(resource_type, resource_id)
            manifest_adapter = adapter if adapter is not None else ProjectArtifactManifestAdapter(project_path)
            try:
                observation = manifest_adapter.inspect_artifact_content(artifact_path)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                raise PresentationUnavailableError(
                    "current media manifest cannot be inspected",
                    resource_id=resource_id,
                ) from exc
            key = (
                ArtifactKey.episode_audio(selected.target.episode, resource_id)
                if resource_type == "audio"
                else ArtifactKey.episode_video(selected.target.episode, resource_id)
            )
            expected = ArtifactManifestEntry(artifact_path=artifact_path, basis_digest=selected.target.basis.digest)
            current_entry = (
                manifest_entries.get(key) if manifest_entries is not None else manifest_adapter.get_entry(key)
            )
            if observation.blocker is not None or not observation.present or current_entry != expected:
                raise PresentationUnavailableError(
                    "current media selection is not backed by its typed manifest entry",
                    resource_id=resource_id,
                )
            if observation.file_stat is None or observation.content_digest is None:
                raise PresentationUnavailableError(
                    "current media file is unavailable",
                    resource_id=resource_id,
                )
            canonical_digest = prefixed(observation.content_digest)
            try:
                selected_digest = snapshot_digest or self._content_digest(selected.path)
            except (OSError, TypeError, ValueError) as exc:
                raise PresentationUnavailableError(
                    "current media selection cannot be verified",
                    resource_id=resource_id,
                ) from exc
            if canonical_digest != selected_digest:
                raise PresentationUnavailableError(
                    "current media and selected version snapshot differ",
                    resource_id=resource_id,
                )
            return selected_digest

        artifact_path = self._require_current_manifest_pointer(
            project_path=project_path,
            resource_type=resource_type,
            resource_id=resource_id,
            selected=selected,
            adapter=adapter,
            manifest_entries=manifest_entries,
        )
        if artifact_path is None:
            return snapshot_digest
        try:
            canonical = safe_join(project_path, artifact_path, require_file=True)
        except (FileNotFoundError, ValueError) as exc:
            raise PresentationUnavailableError(
                "current media file is unavailable",
                resource_id=resource_id,
            ) from exc
        try:
            canonical_digest = self._content_digest(canonical)
            selected_digest = snapshot_digest or self._content_digest(selected.path)
        except (OSError, TypeError, ValueError) as exc:
            raise PresentationUnavailableError(
                "current media selection cannot be verified",
                resource_id=resource_id,
            ) from exc
        if canonical_digest != selected_digest:
            raise PresentationUnavailableError(
                "current media and selected version snapshot differ",
                resource_id=resource_id,
            )
        return selected_digest

    @staticmethod
    def _require_current_manifest_pointer(
        *,
        project_path: Path,
        resource_type: str,
        resource_id: str,
        selected: _SelectedVersion,
        adapter: ProjectArtifactManifestAdapter | None = None,
        manifest_entries: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None,
    ) -> str | None:
        if selected.selection != "current" or selected.target is None:
            return None
        artifact_path = resource_relative_path(resource_type, resource_id)
        manifest_adapter = adapter if adapter is not None else ProjectArtifactManifestAdapter(project_path)
        try:
            observation = manifest_adapter.inspect_artifact(artifact_path)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise PresentationUnavailableError(
                "current media manifest cannot be inspected",
                resource_id=resource_id,
            ) from exc
        key = (
            ArtifactKey.episode_audio(selected.target.episode, resource_id)
            if resource_type == "audio"
            else ArtifactKey.episode_video(selected.target.episode, resource_id)
        )
        expected = ArtifactManifestEntry(artifact_path=artifact_path, basis_digest=selected.target.basis.digest)
        current_entry = manifest_entries.get(key) if manifest_entries is not None else manifest_adapter.get_entry(key)
        if observation.blocker is not None or not observation.present or current_entry != expected:
            raise PresentationUnavailableError(
                "current media selection is not backed by its typed manifest entry",
                resource_id=resource_id,
            )
        return artifact_path

    @staticmethod
    def _current_episode_script(project: Mapping[str, Any], episode: int) -> str:
        entries = project.get("episodes")
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, Mapping) and entry.get("episode") == episode:
                script_file = entry.get("script_file")
                if isinstance(script_file, str) and script_file:
                    return ProjectManager.normalize_script_filename(script_file)
        raise PresentationUnavailableError(f"episode script is unavailable: {episode}")

    @staticmethod
    def _find_item(script: dict[str, Any], resource_id: str) -> tuple[dict[str, Any], str]:
        items, id_field, kind = resolve_items(script)
        item = next(
            (
                candidate
                for candidate in items
                if isinstance(candidate, dict) and str(candidate.get(id_field)) == resource_id
            ),
            None,
        )
        if item is None:
            raise PresentationUnavailableError(f"script unit is unavailable: {resource_id}")
        return item, kind

    @staticmethod
    def _video_currency(
        *,
        project_path: Path,
        project: dict[str, Any],
        script: dict[str, Any],
        resource_type: str,
        resource_id: str,
        record: Mapping[str, Any],
        basis: ArtifactBasisDescriptor,
        item_index: int | None = None,
    ) -> MediaCurrency:
        if is_uploaded_video_version(resource_type, record):
            return "current"
        current = build_current_video_artifact_basis(
            project_path=project_path,
            project=project,
            script=script,
            resource_type=resource_type,
            resource_id=resource_id,
            version_metadata=record,
            item_index=item_index,
        )
        return "current" if current == basis else "stale"

    @staticmethod
    def _audio_currency(
        *,
        preparation: Any,
        basis: ArtifactBasisDescriptor,
    ) -> MediaCurrency:
        expected = ArtifactBasisDescriptor.from_basis(build_narration_audio_basis(preparation))
        return "current" if expected == basis else "stale"

    def _build_media_sync(
        self,
        selected: _SelectedVersion,
        *,
        resource_id: str | None = None,
        basis: ArtifactBasisDescriptor,
        currency: MediaCurrency,
        video: bool,
        content_digest: str | None,
    ) -> PresentationMedia:
        metadata = version_media(selected.record)
        measured = (metadata.video_us if video else metadata.audio_us) if metadata else None
        duration = measured / 1_000_000 if measured else None
        if duration is None:
            raise PresentationUnavailableError(
                f"selected media duration is unavailable: {selected.relative_path}",
                resource_id=resource_id,
            )
        try:
            observed_digest = content_digest or self._content_digest(selected.path)
            evidence = SelectedMediaEvidence(
                basis=basis,
                content_digest=observed_digest,
                actual_duration_seconds=round(duration * 1_000_000) / 1_000_000,
            )
        except (OSError, TypeError, ValueError) as exc:
            raise PresentationUnavailableError(
                f"selected media cannot be inspected: {selected.relative_path}",
                resource_id=resource_id,
            ) from exc
        return PresentationMedia(
            artifact_path=selected.relative_path,
            version=selected.version,
            selection=selected.selection,
            currency=currency,
            evidence=evidence,
        )

    async def _materialize_media(
        self,
        selected: _SelectedVersion,
        *,
        resource_id: str | None = None,
        basis: ArtifactBasisDescriptor,
        currency: MediaCurrency,
        video: bool,
        content_digest: str | None,
    ) -> PresentationMedia:
        metadata = version_media(selected.record)
        measured = (metadata.video_us if video else metadata.audio_us) if metadata else None
        duration = (
            await self._duration_probe(selected.path)
            if self._duration_probe
            else (measured / 1_000_000 if measured else None)
        )
        if duration is None:
            raise PresentationUnavailableError(
                f"selected media duration is unavailable: {selected.relative_path}",
                resource_id=resource_id,
            )
        try:
            observed_digest = content_digest or await asyncio.to_thread(self._content_digest, selected.path)
            evidence = SelectedMediaEvidence(
                basis=basis,
                content_digest=observed_digest,
                actual_duration_seconds=round(duration * 1_000_000) / 1_000_000,
            )
        except (OSError, TypeError, ValueError) as exc:
            raise PresentationUnavailableError(
                f"selected media cannot be inspected: {selected.relative_path}",
                resource_id=resource_id,
            ) from exc
        return PresentationMedia(
            artifact_path=selected.relative_path,
            version=selected.version,
            selection=selected.selection,
            currency=currency,
            evidence=evidence,
        )

    def _persist_current_batch(
        self,
        *,
        project_name: str,
        project_path: Path,
        versions: VersionManager,
        snapshot: _EpisodeSnapshot,
        resource_type: str,
        units: Sequence[_PreparedUnitResult],
    ) -> list[MaterializedPresentation]:
        if not units:
            return []
        keys: list[tuple[str, str]] = [(resource_type, unit.resource_id) for unit in units]
        keys.extend(("audio", unit.resource_id) for unit in units if unit.selected_audio is not None)
        with self._project_manager.locked_project_script_snapshot(
            project_name,
            snapshot.script_file,
        ) as (current_project, current_script):
            if current_project != snapshot.project or current_script != snapshot.script:
                raise _PresentationSelectionChanged
            with versions.locked_version_batch(), versions.sqlite.read_session():
                current_records = versions.get_current_records_bulk(keys)
                adapter = ProjectArtifactManifestAdapter(project_path)
                with adapter.batch_inspect():
                    manifest_entries = adapter.read_snapshot().entries
                    for unit in units:
                        current_video = self._selection_from_record(
                            project_path=project_path,
                            resource_type=resource_type,
                            resource_id=unit.resource_id,
                            record=current_records.get((resource_type, unit.resource_id)),
                            selection="current",
                        )
                        if current_video.target is None:
                            current_video = replace(current_video, target=unit.selected_video.target)
                        if current_video != unit.selected_video:
                            raise _PresentationSelectionChanged
                        self._require_current_manifest_pointer(
                            project_path=project_path,
                            resource_type=resource_type,
                            resource_id=unit.resource_id,
                            selected=current_video,
                            adapter=adapter,
                            manifest_entries=manifest_entries,
                        )
                        if unit.selected_audio is not None:
                            current_audio = self._selection_from_record(
                                project_path=project_path,
                                resource_type="audio",
                                resource_id=unit.resource_id,
                                record=current_records.get(("audio", unit.resource_id)),
                                selection="current",
                            )
                            if current_audio != unit.selected_audio:
                                raise _PresentationSelectionChanged
                            self._require_current_manifest_pointer(
                                project_path=project_path,
                                resource_type="audio",
                                resource_id=unit.resource_id,
                                selected=current_audio,
                                adapter=adapter,
                                manifest_entries=manifest_entries,
                            )
                    return self._persist_batch_under_locks(
                        project_path=project_path,
                        adapter=adapter,
                        manifest_entries=manifest_entries,
                        units=units,
                    )

    def _persist_current(
        self,
        *,
        project_name: str,
        project_path: Path,
        versions: VersionManager,
        resource_id: str,
        result: MaterializedPresentation,
        project_snapshot: dict[str, Any],
        script_snapshot: dict[str, Any],
        selected_video: _SelectedVersion,
        selected_audio: _SelectedVersion | None,
    ) -> MaterializedPresentation:
        with self._project_manager.locked_project_script_snapshot(
            project_name,
            result.script_file,
        ) as (current_project, current_script):
            if current_project != project_snapshot or current_script != script_snapshot:
                raise _PresentationSelectionChanged
            with versions.locked_version_snapshot(result.resource_type, resource_id):
                adapter = ProjectArtifactManifestAdapter(project_path)
                with adapter.batch_inspect():
                    manifest_entries = adapter.read_snapshot().entries
                    current_video = self._load_selection(
                        project_path=project_path,
                        versions=versions,
                        resource_type=result.resource_type,
                        resource_id=resource_id,
                        version=None,
                    )
                    if current_video.target is None:
                        current_video = replace(current_video, target=selected_video.target)
                    if current_video != selected_video:
                        raise _PresentationSelectionChanged
                    self._require_current_manifest_pointer(
                        project_path=project_path,
                        resource_type=result.resource_type,
                        resource_id=resource_id,
                        selected=current_video,
                        adapter=adapter,
                        manifest_entries=manifest_entries,
                    )
                    if selected_audio is not None:
                        current_audio = self._load_selection(
                            project_path=project_path,
                            versions=versions,
                            resource_type="audio",
                            resource_id=resource_id,
                            version=None,
                        )
                        if current_audio != selected_audio:
                            raise _PresentationSelectionChanged
                        self._require_current_manifest_pointer(
                            project_path=project_path,
                            resource_type="audio",
                            resource_id=resource_id,
                            selected=current_audio,
                            adapter=adapter,
                            manifest_entries=manifest_entries,
                        )
                    return self._persist_batch_under_locks(
                        project_path=project_path,
                        adapter=adapter,
                        manifest_entries=manifest_entries,
                        units=(
                            _PreparedUnitResult(
                                resource_id=resource_id,
                                result=result,
                                selected_video=selected_video,
                                selected_audio=selected_audio,
                            ),
                        ),
                    )[0]

    @staticmethod
    def _persist_batch_under_locks(
        *,
        project_path: Path,
        adapter: ProjectArtifactManifestAdapter,
        manifest_entries: Mapping[ArtifactKey, ArtifactManifestEntry],
        units: Sequence[_PreparedUnitResult],
    ) -> list[MaterializedPresentation]:
        committed_results: list[MaterializedPresentation] = []
        dirty_files: list[tuple[Path, bytes | None, bytes]] = []
        dirty_manifest_specs: list[tuple[ArtifactKey, str, ArtifactBasis]] = []
        seen_manifest_keys: set[ArtifactKey] = set()

        for unit in units:
            result = unit.result
            presentation = result.presentation
            subtitle_path, presentation_path = presentation_artifact_paths(
                result.episode,
                unit.resource_id,
                presentation.variant,
            )
            committed = MaterializedPresentation(
                episode=result.episode,
                resource_type=result.resource_type,
                script_file=result.script_file,
                presentation=presentation,
                subtitle_artifact_path=subtitle_path,
                presentation_artifact_path=presentation_path,
            )
            committed_results.append(committed)

            subtitle_file = safe_join(project_path, subtitle_path)
            presentation_file = safe_join(project_path, presentation_path)
            subtitle_snapshot = subtitle_file.read_bytes() if subtitle_file.is_file() else None
            presentation_snapshot = presentation_file.read_bytes() if presentation_file.is_file() else None
            subtitle_bytes = serialize_json_bytes(presentation.subtitle_artifact_dict())
            presentation_bytes = serialize_json_bytes(committed.to_dict())

            if subtitle_snapshot != subtitle_bytes:
                dirty_files.append((subtitle_file, subtitle_snapshot, subtitle_bytes))
            if presentation_snapshot != presentation_bytes:
                dirty_files.append((presentation_file, presentation_snapshot, presentation_bytes))

            subtitle_key = ArtifactKey.episode_subtitle(result.episode, unit.resource_id, presentation.variant)
            presentation_key = ArtifactKey.episode_presentation(result.episode, unit.resource_id, presentation.variant)
            expected_subtitle = ArtifactManifestEntry(
                artifact_path=subtitle_path,
                basis_digest=presentation.subtitle_basis.digest,
            )
            expected_presentation = ArtifactManifestEntry(
                artifact_path=presentation_path,
                basis_digest=presentation.presentation_basis.digest,
            )
            if subtitle_key not in seen_manifest_keys and manifest_entries.get(subtitle_key) != expected_subtitle:
                seen_manifest_keys.add(subtitle_key)
                dirty_manifest_specs.append((subtitle_key, subtitle_path, presentation.subtitle_basis))
            if (
                presentation_key not in seen_manifest_keys
                and manifest_entries.get(presentation_key) != expected_presentation
            ):
                seen_manifest_keys.add(presentation_key)
                dirty_manifest_specs.append((presentation_key, presentation_path, presentation.presentation_basis))

        # 热路径快速返回：所有产物文件字节与 Manifest 登记均已最新，无需写盘或刷盘。
        if not dirty_files and not dirty_manifest_specs:
            return committed_results

        parent_dirs = {file_path.parent for file_path, _, _ in dirty_files}
        for parent in parent_dirs:
            parent.mkdir(parents=True, exist_ok=True)

        attempted_files: list[tuple[Path, bytes | None]] = []
        prior_manifest_entries: dict[ArtifactKey, ArtifactManifestEntry | None] = {}
        target_manifest_entries: dict[ArtifactKey, ArtifactManifestEntry] = {}
        manifest_attempted = False
        try:
            journal_batched = bool(dirty_files) and active_journal(project_path) is not None
            if journal_batched:
                track_write(*(file_path for file_path, _, _ in dirty_files))
            for file_path, prior_snapshot, target_bytes in dirty_files:
                attempted_files.append((file_path, prior_snapshot))
                atomic_write_bytes(file_path, target_bytes, journal=not journal_batched)

            if dirty_manifest_specs:
                for key, artifact_path, basis in dirty_manifest_specs:
                    normalized_path, content = observe_registered_artifact(adapter, key, artifact_path)
                    prior_manifest_entries[key] = manifest_entries.get(key)
                    target_manifest_entries[key] = ArtifactManifestEntry(
                        artifact_path=normalized_path,
                        basis_digest=basis.digest,
                        content=content,
                    )
                manifest_attempted = True
                changed = adapter.replace_entries_if_matches_atomically(
                    expected=prior_manifest_entries,
                    replacements=target_manifest_entries,
                )
                if not changed:
                    current_entries = adapter.read_snapshot().entries
                    if any(current_entries.get(key) != entry for key, entry in target_manifest_entries.items()):
                        raise _PresentationSelectionChanged
        except BaseException:
            try:
                for file_path, prior_snapshot in reversed(attempted_files):
                    _restore_file_if_changed(file_path, prior_snapshot)
                if manifest_attempted and prior_manifest_entries:
                    restored = adapter.replace_entries_if_matches_atomically(
                        expected=target_manifest_entries,
                        replacements=prior_manifest_entries,
                    )
                    if not restored:
                        for key, prior_entry in prior_manifest_entries.items():
                            _restore_entry(adapter, key, prior_entry)
            except BaseException as rollback_error:
                raise RuntimeError(
                    "presentation materialization failed and rollback was incomplete"
                ) from rollback_error
            raise
        return committed_results


def is_presentation_version_available(resource_type: str, record: Mapping[str, Any]) -> bool:
    """Report whether the shared reader can present a video version without restoring it."""

    if resource_type not in {"videos", "reference_videos"}:
        return False
    try:
        _presentation_restore_target(resource_type, record)
    except TypeError, ValueError:
        return False
    return True


def _presentation_restore_target(
    resource_type: str,
    record: Mapping[str, Any],
) -> TypedMediaRestoreTarget | None:
    if is_uploaded_video_version(resource_type, record):
        return None
    return parse_typed_media_version_target(resource_type, record)


def _restore_file_if_changed(path: Path, snapshot: bytes | None) -> None:
    current = path.read_bytes() if path.is_file() else None
    if current != snapshot:
        _restore_file(path, snapshot)


def _restore_file(path: Path, snapshot: bytes | None) -> None:
    if snapshot is None:
        path.unlink(missing_ok=True)
    else:
        atomic_write_bytes(path, snapshot)


def _restore_entry(
    adapter: ProjectArtifactManifestAdapter,
    key: ArtifactKey,
    entry: ArtifactManifestEntry | None,
) -> None:
    if entry is None:
        adapter.delete_entry(key)
    else:
        adapter.put_entry(key, entry)


__all__ = [
    "MaterializedEpisode",
    "MaterializedPresentation",
    "PresentationReadModelService",
    "PresentationUnavailableError",
    "is_presentation_version_available",
    "presentation_artifact_paths",
]
