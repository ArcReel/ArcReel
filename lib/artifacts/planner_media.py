"""类型化媒体、语音呈现、成片、BGM 与剪映草稿目标态规划。"""

import json
import os
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactContentFacts,
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactManifestError,
)
from lib.artifacts.artifact_version_provenance import (
    is_uploaded_video_version,
    matching_grid_basis,
    parse_typed_media_version_target,
    uploaded_video_version_basis,
)
from lib.artifacts.media_artifact_currency import (
    build_current_audio_artifact_basis,
    build_current_video_artifact_basis,
)
from lib.artifacts.planner_assets import AssetAndGridPlannerMixin
from lib.artifacts.planner_context import (
    EpisodeScriptInputs,
    PersistedPresentationProof,
    inspect_registered_media,
    normalize_script_binding,
    selected_media_record,
)
from lib.artifacts.version_manager import VersionManager, selected_manual_upload_snapshot
from lib.artifacts.video_visual_provenance import resolve_video_aspect_ratio
from lib.artifacts.visual_artifact_provenance import (
    UPLOADED_VIDEO_BASIS_KIND,
)
from lib.bgm.library import bgm_basis, bgm_key, read_bgm_library
from lib.edit_timeline.materials import project_sources
from lib.infra.content_digest import prefixed_sha256_file, unprefixed
from lib.jianying_draft.basis import (
    DraftNarration,
    DraftUnitBasis,
    build_jianying_draft_basis,
    draft_unit_ids,
    effective_unit_variant,
    jianying_draft_artifact_path,
)
from lib.project.project_schema import (
    parse_project_schema_version,
)
from lib.project.resource_paths import resource_relative_path
from lib.speech.narration_delivery import POST_PRODUCTION, USE_TTS
from lib.speech.speech_artifact_provenance import (
    PRESENTATION_WITHOUT_TRANSITION_SCHEMA_VERSION,
    RenditionVariant,
    SelectedMediaEvidence,
    build_blocked_subtitle_basis,
    build_legacy_transition_presentation_basis,
    build_presentation_basis,
)
from lib.speech.speech_composition import (
    SpeechComposition,
    SpeechFieldLocation,
    SpeechInputUtterance,
    SpeechPreparation,
    SpeechUnitSnapshot,
    admit_script_unit,
)
from lib.speech.speech_presentation import (
    PresentationMedia,
    SpeechPresentation,
    materialize_speech_presentation,
    presentation_artifact_paths,
)


class MediaAndPresentationPlannerMixin(AssetAndGridPlannerMixin):
    """规划音频/视频、持久化呈现、成片、BGM 与剪映草稿的目标态条目。"""

    def _add_if_present(self, key: ArtifactKey, artifact_path: str, basis: ArtifactBasis) -> None:
        if basis.kind in {"artifact-visual/grid-composite", "artifact-visual/grid-member"}:
            entry = self.manifest_snapshot.entries.get(key) if self.manifest_snapshot else None
            if entry is not None and entry.basis_digest != basis.digest:
                bucket = "grids" if basis.kind == "artifact-visual/grid-composite" else "storyboards"
                resource_id = str(key.components[1])
                histories = self._load_versions([(bucket, resource_id)], selected_only=True).get(bucket)
                history = histories.get(resource_id) if isinstance(histories, Mapping) else None
                record = selected_media_record(history) if isinstance(history, Mapping) else None
                if record is not None:
                    basis = matching_grid_basis(basis, bucket, resource_id, record)
        super()._add_if_present(key, artifact_path, basis)

    def _plan_typed_media(self, target: str | None = None, kind: str | None = None) -> None:
        if "typed-media" in self._planned:
            return
        planned_items: list[tuple[EpisodeScriptInputs, Mapping[str, Any], str, str, str, ArtifactKey]] = []
        media_keys: list[tuple[str, str]] = []
        for episode in self.episodes:
            for item in self._items_for(episode, target):
                resource_id = str(item[episode.id_field])
                assets = item.get("generated_assets")
                if not isinstance(assets, Mapping):
                    continue
                audio_path = assets.get("narration_audio")
                if (
                    isinstance(audio_path, str)
                    and audio_path
                    and item.get("needs_replan") is not True
                    and kind != "episode-video"
                ):
                    planned_items.append(
                        (
                            episode,
                            item,
                            resource_id,
                            "audio",
                            audio_path,
                            ArtifactKey.episode_audio(episode.episode, resource_id),
                        )
                    )
                    if audio_path == resource_relative_path("audio", resource_id):
                        media_keys.append(("audio", resource_id))
                video = (
                    episode.video_input(resource_id, record_gaps=self._records_gaps)
                    if kind != "episode-audio"
                    else None
                )
                if video is not None:
                    resource_type, video_path = video
                    planned_items.append(
                        (
                            episode,
                            item,
                            resource_id,
                            resource_type,
                            video_path,
                            ArtifactKey.episode_video(episode.episode, resource_id),
                        )
                    )
                    if video_path == resource_relative_path(resource_type, resource_id):
                        media_keys.append((resource_type, resource_id))
        versions: Mapping[tuple[str, str], Mapping[str, Any] | None] = {}
        if media_keys:
            missing_keys = [key for key in dict.fromkeys(media_keys) if key not in self._selected_versions_cache]
            if missing_keys:
                loaded = self._load_versions(missing_keys, selected_only=True)
                for res_type, res_id in missing_keys:
                    bucket = loaded.get(res_type)
                    entry = bucket.get(res_id) if isinstance(bucket, Mapping) else None
                    self._selected_versions_cache[res_type, res_id] = entry if isinstance(entry, Mapping) else None
            versions = self._selected_versions_cache
        for episode, item, resource_id, resource_type, artifact_path, artifact_key in planned_items:
            self._plan_one_typed_media(
                episode=episode,
                item=item,
                resource_id=resource_id,
                resource_type=resource_type,
                artifact_path=artifact_path,
                key=artifact_key,
                preloaded_resource=versions.get((resource_type, resource_id)),
                has_preloaded=(resource_type, resource_id) in versions,
            )
        if target is None:
            self._planned.add("typed-media")

    def _plan_one_typed_media(
        self,
        *,
        episode: EpisodeScriptInputs,
        item: Mapping[str, Any],
        resource_id: str,
        resource_type: str,
        artifact_path: str,
        key: ArtifactKey,
        preloaded_resource: Mapping[str, Any] | None = None,
        has_preloaded: bool = False,
    ) -> None:
        if artifact_path != resource_relative_path(resource_type, resource_id):
            self._skip(key, artifact_path, "script points at a non-canonical media path")
            return
        if has_preloaded:
            resource = preloaded_resource
        else:
            resource_bucket = self._load_versions([(resource_type, resource_id)], selected_only=True).get(resource_type)
            resource = resource_bucket.get(resource_id) if isinstance(resource_bucket, Mapping) else None
        if not isinstance(resource, Mapping):
            self._skip(key, artifact_path, "version history has no record for this media")
            return
        record = selected_media_record(resource)
        if record is None:
            self._skip(key, artifact_path, "version history has no selected version")
            return
        if is_uploaded_video_version(resource_type, record):
            if self.manifest_snapshot is None:
                uploaded = self._selected_upload_digest(resource, resource_type, artifact_path)
            elif selected_manual_upload_snapshot(resource, resource_type) is not None:
                uploaded = self._registered_media_digest(key, artifact_path)
            else:
                uploaded = None
            if uploaded is None:
                self._skip(key, artifact_path, "uploaded video snapshot cannot be verified")
                return
            try:
                basis = uploaded_video_version_basis(record, snapshot_digest=uploaded)
            except ValueError as exc:
                self._skip(key, artifact_path, str(exc))
                return
            self.bases[key] = basis
            self.entries[key] = self._media_entry(artifact_path, basis.digest, uploaded)
            return
        try:
            target = parse_typed_media_version_target(resource_type, record)
        except TypeError, ValueError:
            self._skip(
                key,
                artifact_path,
                "selected version lacks typed provenance",
                category="legacy_audio_basis" if resource_type == "audio" else None,
            )
            return
        if target.episode != episode.episode or normalize_script_binding(target.script_file) != episode.script_file:
            self._skip(key, artifact_path, "selected version was generated for another episode or script")
            return
        snapshot_rel = record.get("file")
        if not VersionManager.is_managed_snapshot_path(resource_type, snapshot_rel):
            self._skip(key, artifact_path, "selected version snapshot is not a managed history path")
            return
        if self.manifest_snapshot is not None:
            artifact_digest = self._registered_media_digest(key, artifact_path)
            if artifact_digest is None:
                self._skip(key, artifact_path, "current media file is not the registered version")
                return
        else:
            artifact_digest = self._prove_media_snapshot(key, artifact_path, cast(str, snapshot_rel))
            if artifact_digest is None:
                return
        try:
            if resource_type == "audio":
                current_basis = build_current_audio_artifact_basis(
                    item=item,
                    skeleton_kind=episode.kind,
                    version_record=record,
                )
            else:
                current_basis = build_current_video_artifact_basis(
                    project_path=self.project_dir,
                    project=self.project,
                    script=episode.script,
                    item_index=episode.positions[resource_id],
                    resource_type=resource_type,
                    resource_id=resource_id,
                    version_metadata=record,
                )
        except KeyError, OSError, TypeError, ValueError:
            self._skip(key, artifact_path, "current basis cannot be projected from the script")
            return
        if current_basis is None:
            self._skip(key, artifact_path, "current basis cannot be projected from the script")
            return
        if self._activation_mode and not self.allow_stale_formal_targets and current_basis != target.basis:
            self._skip(key, artifact_path, "selected version was generated from content that is no longer current")
            return
        self.entries[key] = self._media_entry(artifact_path, current_basis.digest, artifact_digest)

    def _prove_media_snapshot(self, key: ArtifactKey, artifact_path: str, snapshot_rel: str) -> str | None:
        """激活与登记前的证明：正式文件与选中版本快照字节一致时返回其内容指纹；不成立时记账并返回 ``None``。"""

        observation = self.adapter.inspect_artifact_content(artifact_path)
        if observation.blocker is not None:
            self._skip_blocked(key, artifact_path, observation.blocker)
            return None
        if self.runtime is None and not observation.present:
            self.absent_paths.add(self.project_dir / observation.artifact_path)
        snapshot_observation = self.adapter.inspect_artifact_content(snapshot_rel)
        if snapshot_observation.blocker is not None and snapshot_observation.blocker.code == "artifact_unreadable":
            self._skip(key, artifact_path, "selected version snapshot cannot be read", category="unreadable")
            return None
        if self.runtime is None and snapshot_observation.blocker is None and not snapshot_observation.present:
            self.absent_paths.add(self.project_dir / snapshot_observation.artifact_path)
        if not observation.present or snapshot_observation.blocker is not None or not snapshot_observation.present:
            self._skip(key, artifact_path, "current media file or its version snapshot is missing")
            return None
        artifact = self.project_dir.joinpath(*Path(observation.artifact_path).parts)
        snapshot = self.project_dir.joinpath(*Path(snapshot_observation.artifact_path).parts)
        if (
            observation.file_stat is not None
            and snapshot_observation.file_stat is not None
            and os.path.samestat(observation.file_stat, snapshot_observation.file_stat)
        ):
            self._skip(key, artifact_path, "current media file is the version snapshot itself")
            return None
        artifact_digest = observation.content_digest
        if artifact_digest is None:
            self._skip(key, artifact_path, "current media file cannot be read", category="unreadable")
            return None
        snapshot_digest = snapshot_observation.content_digest
        if snapshot_digest is None:
            self._skip(key, artifact_path, "selected version snapshot cannot be read", category="unreadable")
            return None
        self._remember_dependency_digest(artifact, artifact_digest)
        self._remember_dependency_digest(snapshot, snapshot_digest)
        if artifact_digest != snapshot_digest:
            self._skip(key, artifact_path, "current media file differs from the selected version snapshot")
            return None
        self._proven_media_stats[artifact_path] = (artifact_digest, observation.file_stat)
        if self.shared_observations is not None:
            self.shared_observations[artifact_path] = observation
            self.shared_observations[snapshot_rel] = snapshot_observation
        return artifact_digest

    def _registered_media_digest(self, key: ArtifactKey, artifact_path: str) -> str | None:
        """时效判定：正式文件就是清单登记的那个版本时返回登记的内容指纹，否则 ``None``。

        字节数与纳秒 mtime 都与登记的内容事实一致就认定没变，不读文件内容；任一项不一致才完整取指纹
        与登记的比对。登记的 mtime 不早于清单文件自身的 mtime 时，同一时间戳内的改写可能不改变任何
        stat 项，按 racy 处理，退化为完整比对（同 git 以 index 文件为参照的做法）。没有内容事实的
        条目无从证明，返回 ``None``。
        """

        assert self.manifest_snapshot is not None
        observation, digest = inspect_registered_media(
            self.adapter, self.manifest_snapshot, key, artifact_path, self.observe(artifact_path)
        )
        if self.shared_observations is not None:
            self.shared_observations[artifact_path] = observation
        return digest

    def _media_entry(self, artifact_path: str, basis_digest: str, proven_digest: str) -> ArtifactManifestEntry:
        """视频与音频的规划条目。激活模式下证明成立时顺带记下正式文件的内容事实（与 v18 补录同一条规则）：
        size 与 mtime 取自重新取指纹的同一描述符，指纹须与证明时一致。"""

        entry = ArtifactManifestEntry(artifact_path=artifact_path, basis_digest=basis_digest)
        if not self._activation_mode:
            return entry
        cached_stat = self._proven_media_stats.get(artifact_path)
        if cached_stat is not None and cached_stat[0] == proven_digest:
            file_stat = cached_stat[1]
        else:
            observation = self.adapter.inspect_artifact_content(artifact_path)
            file_stat = observation.file_stat if observation.content_digest == proven_digest else None
        if file_stat is None:
            return entry
        return replace(
            entry,
            content=ArtifactContentFacts(
                digest=proven_digest,
                size=file_stat.st_size,
                mtime_ns=file_stat.st_mtime_ns,
            ),
        )

    def _plan_persisted_presentations(self, target: str | None = None) -> None:
        """Rebuild only complete, internally provable persisted presentation pairs."""

        if "persisted-presentations" in self._planned:
            return
        self._plan_typed_media(target)
        for episode in self.episodes:
            for item in self._items_for(episode, target):
                if item.get("needs_replan") is True:
                    continue
                resource_id = str(item[episode.id_field])
                for variant in (POST_PRODUCTION, USE_TTS):
                    subtitle_path, presentation_path = presentation_artifact_paths(
                        episode.episode,
                        resource_id,
                        variant,
                    )
                    subtitle = self._read_optional_json_artifact(subtitle_path)
                    presentation = self._read_optional_json_artifact(presentation_path)
                    if subtitle is None or presentation is None:
                        continue
                    proof = self._prove_persisted_presentation(
                        episode=episode,
                        item=item,
                        resource_id=resource_id,
                        variant=variant,
                        subtitle_path=subtitle_path,
                        presentation_path=presentation_path,
                        subtitle=subtitle,
                        presentation=presentation,
                    )
                    if proof is None:
                        if self.allow_stale_formal_targets:
                            self._record_unselected_media_presentation(
                                episode=episode,
                                item=item,
                                resource_id=resource_id,
                                variant=variant,
                                subtitle_path=subtitle_path,
                                presentation_path=presentation_path,
                                subtitle=subtitle,
                                presentation=presentation,
                            )
                        continue
                    presentation_key = ArtifactKey.episode_presentation(episode.episode, resource_id, variant)
                    if proof.current_presentation_basis is not None and proof.admitted:
                        self.current_presentation_bases[presentation_key] = proof.current_presentation_basis
                    subtitle_basis = (
                        proof.frozen.subtitle_basis if self._activation_mode else proof.current_subtitle_basis
                    )
                    presentation_basis = (
                        proof.frozen_presentation_basis if self._activation_mode else proof.current_presentation_basis
                    )
                    if subtitle_basis is not None:
                        self.entries[ArtifactKey.episode_subtitle(episode.episode, resource_id, variant)] = (
                            ArtifactManifestEntry(
                                artifact_path=subtitle_path,
                                basis_digest=subtitle_basis.digest,
                            )
                        )
                    if presentation_basis is not None:
                        self.entries[presentation_key] = ArtifactManifestEntry(
                            artifact_path=presentation_path,
                            basis_digest=presentation_basis.digest,
                        )
        if target is None:
            self._planned.add("persisted-presentations")

    def proven_narrated_presentations(
        self,
    ) -> Iterator[tuple[str, str, Mapping[str, Any], SpeechPresentation, SpeechPreparation]]:
        """Yield verified persisted TTS presentations, including those bound to historical snapshots."""
        self.load_episodes()
        self._plan_typed_media()
        for episode in self.episodes:
            for item in episode.items:
                unit = str(item[episode.id_field])
                sub, pres = presentation_artifact_paths(episode.episode, unit, USE_TTS)
                presentation = self._read_optional_json_artifact(pres)
                subtitle = self._read_optional_json_artifact(sub)
                if presentation is None or subtitle is None:
                    continue
                proof = self._prove_persisted_presentation(
                    episode=episode,
                    item=item,
                    resource_id=unit,
                    variant=USE_TTS,
                    subtitle_path=sub,
                    presentation_path=pres,
                    subtitle=subtitle,
                    presentation=presentation,
                    allow_unselected_media=True,
                    require_current_basis=False,
                )
                if proof is not None:
                    yield sub, pres, presentation, proof.frozen, proof.preparation

    def _record_unselected_media_presentation(
        self,
        *,
        episode: EpisodeScriptInputs,
        item: Mapping[str, Any],
        resource_id: str,
        variant: RenditionVariant,
        subtitle_path: str,
        presentation_path: str,
        subtitle: Mapping[str, Any],
        presentation: Mapping[str, Any],
    ) -> None:
        """单元换了选中视频或音频后，按旧版本物化的字幕与呈现暂不适用。

        只有对它们自己依据的视频与音频版本仍完整自证时才记下正式路径；其余证明不了的原因照常不记。
        """

        proof = self._prove_persisted_presentation(
            episode=episode,
            item=item,
            resource_id=resource_id,
            variant=variant,
            subtitle_path=subtitle_path,
            presentation_path=presentation_path,
            subtitle=subtitle,
            presentation=presentation,
            allow_unselected_media=True,
        )
        if proof is None:
            return
        self.unselected_media_formal_paths[ArtifactKey.episode_subtitle(episode.episode, resource_id, variant)] = (
            subtitle_path
        )
        self.unselected_media_formal_paths[ArtifactKey.episode_presentation(episode.episode, resource_id, variant)] = (
            presentation_path
        )

    def _timeline(self, episode: int, timeline_id: str):
        from lib.edit_timeline.store import document_relpath, read_timeline_document

        relative = document_relpath(episode, timeline_id)
        if self._safe_present_path(relative) is None:
            return None
        return read_timeline_document(
            self.project_dir,
            episode,
            timeline_id,
            read_bytes=lambda _: self._read_dependency(relative, "edit timeline"),
        )

    def _plan_final_cut(self, key: ArtifactKey) -> None:
        """Rebuild one final cut basis from its edit timeline's latest revision.

        Final cuts are only registered by the render that produced them; activation
        never plans them, so a present file without its render-time claim reads missing.
        Narrated or subtitled versions also record each referenced unit's material layer,
        derived like the Jianying draft's from the current presentations.
        """

        from lib.final_cut.basis import (
            FinalCutVariant,
            SubtitleMode,
            current_video_from_history,
            final_cut_artifact_path,
            final_cut_basis,
            output_profile_for_project,
            resolve_final_cut_inputs,
            video_resource_type_for,
        )

        episode_number, timeline_id, narration, subtitles = key.components
        episode = next((candidate for candidate in self.episodes if candidate.episode == episode_number), None)
        if episode is None or type(episode_number) is not int or not isinstance(timeline_id, str):
            return
        document = self._timeline(episode_number, timeline_id)
        if document is None:
            return
        resource_type = video_resource_type_for(episode.kind)
        variant = FinalCutVariant(narration=cast(DraftNarration, narration), subtitles=cast(SubtitleMode, subtitles))
        inputs = resolve_final_cut_inputs(
            document=document,
            revision=document.latest,
            variant=variant,
            profile=output_profile_for_project(self.project, episode.kind),
            script_unit_ids=episode.by_id.keys(),
            video_of=lambda unit_id: current_video_from_history(
                self.project_dir,
                self._load_versions([(resource_type, unit_id)]).get(resource_type, {}).get(unit_id, {}),
                resource_type,
                unit_id,
                self._formal_content_digest,
            ),
            materials=project_sources(self.project_dir, document.latest.content),
        )
        if inputs.missing_video_units:
            return
        if variant.consumes_unit_materials:
            self._plan_persisted_presentations()
            items = episode.by_id
            history = self._load_versions(("audio", name) for name in items)
            inputs = replace(
                inputs,
                units=tuple(
                    self._draft_unit_basis(
                        episode=episode,
                        item=items[unit_id],
                        unit_id=unit_id,
                        narration=variant.narration,
                        versions=history,
                    )
                    for unit_id in draft_unit_ids(document.latest.content, items)
                ),
            )
        self._add_if_present(
            key, final_cut_artifact_path(episode_number, timeline_id, variant), final_cut_basis(inputs)
        )

    def _plan_bgm(self) -> None:
        """上传的 BGM 按字节登记：依据只有正式文件当前字节的内容指纹，文件在场即可证明。"""

        if "bgm" in self._planned:
            return
        for track in read_bgm_library(self.project).values():
            key = bgm_key(track.id)
            observation = self.adapter.inspect_artifact_content(track.file)
            if observation.blocker is not None:
                self._skip_blocked(key, track.file, observation.blocker)
                continue
            if not observation.present or observation.content_digest is None:
                if self.runtime is None and not observation.present:
                    self.absent_paths.add(self.project_dir / observation.artifact_path)
                self._skip(key, track.file, "uploaded BGM file is not present")
                continue
            self._remember_dependency_digest(self.project_dir / observation.artifact_path, observation.content_digest)
            self._add_if_present(key, track.file, bgm_basis(observation.content_digest))
        self._planned.add("bgm")

    def _formal_content_digest(self, artifact_path: str) -> str:
        observation = self.adapter.inspect_artifact_content(artifact_path)
        if observation.blocker is not None:
            raise ArtifactManifestError(observation.blocker.detail)
        if not observation.present or observation.content_digest is None:
            raise ValueError(f"formal artifact input is not present: {observation.artifact_path}")
        self._remember_dependency_digest(self.project_dir / observation.artifact_path, observation.content_digest)
        return observation.content_digest

    def _plan_storyboard_export(self, key: ArtifactKey) -> None:
        from lib.artifacts.manifest_types import StoryboardFormat
        from lib.edit_timeline.preview import preview_media

        number, timeline, kind = cast(tuple[int, str, str], key.components)
        episode = next((e for e in self.episodes if e.episode == number), None)
        if episode and (doc := self._timeline(number, timeline)):
            media = preview_media(
                self.project_dir, self.project, doc, doc.latest, episode.kind, episode.by_id, images_only=True
            )
            fmt = StoryboardFormat(kind)
            self._add_if_present(key, media.storyboard_path(fmt), media.storyboard_basis(fmt))

    def _plan_jianying_draft(self, key: ArtifactKey) -> None:
        """按剪辑时间线的最新修订与各单元当前的呈现模型重建剪映草稿的依据。

        剪映草稿只在渲染时登记，不参与整份激活。剪辑时间线或集已不在时不给出目标；某个视频单元
        没有可证明的当前素材层时，依据把它记为不可用，已登记的草稿读作过期、登记保留。
        """

        episode_number, timeline_id, narration = cast(tuple[int, str, DraftNarration], key.components)
        episode = next((candidate for candidate in self.episodes if candidate.episode == episode_number), None)
        if episode is None:
            return
        document = self._timeline(episode_number, timeline_id)
        if document is None:
            return
        self._plan_persisted_presentations()
        resource_type = "reference_videos" if episode.kind == "video_units" else "videos"
        items = episode.by_id
        versions = self._load_versions((kind, name) for name in items for kind in ("audio", resource_type))
        units = [
            self._draft_unit_basis(
                episode=episode,
                item=items[unit_id],
                unit_id=unit_id,
                narration=narration,
                versions=versions,
            )
            for unit_id in draft_unit_ids(document.latest.content, items)
        ]
        basis = build_jianying_draft_basis(
            timeline_id=timeline_id,
            revision=document.latest,
            narration=narration,
            aspect_ratio=resolve_video_aspect_ratio(self.project, resource_type),
            units=units,
            materials=project_sources(self.project_dir, document.latest.content),
        )
        self._add_if_present(key, jianying_draft_artifact_path(episode_number, timeline_id, narration), basis)

    def _draft_unit_basis(
        self,
        *,
        episode: EpisodeScriptInputs,
        item: Mapping[str, Any],
        unit_id: str,
        narration: DraftNarration,
        versions: Mapping[str, Any],
    ) -> DraftUnitBasis:
        audio_bucket = versions.get("audio")
        audio = audio_bucket.get(unit_id) if isinstance(audio_bucket, Mapping) else None
        audio_version = audio.get("current_version") if isinstance(audio, Mapping) else None
        effective = effective_unit_variant(
            narration,
            admit_script_unit(episode.kind, item).mode,
            has_narration_audio=type(audio_version) is int and audio_version > 0,
        )
        presentation = self.current_presentation_bases.get(
            ArtifactKey.episode_presentation(episode.episode, unit_id, effective)
        )
        if presentation is None:
            return DraftUnitBasis(unit_id, unavailable=True)
        return DraftUnitBasis(unit_id, presentation_digest=presentation.digest)

    def _prove_persisted_presentation(
        self,
        *,
        episode: EpisodeScriptInputs,
        item: Mapping[str, Any],
        resource_id: str,
        variant: RenditionVariant,
        subtitle_path: str,
        presentation_path: str,
        subtitle: Mapping[str, Any],
        presentation: Mapping[str, Any],
        allow_unselected_media: bool = False,
        require_current_basis: bool = True,
    ) -> PersistedPresentationProof | None:
        """Validate a frozen typed presentation and derive its current basis.

        ``allow_unselected_media`` 为真时，视频与音频可按各自记录的历史版本核验（见 :meth:`_presentation_media_pair`）。
        """

        resource_type = "reference_videos" if episode.kind == "video_units" else "videos"
        video_pair = self._presentation_media_pair(
            presentation.get("video"),
            episode=episode,
            resource_id=resource_id,
            resource_type=resource_type,
            allow_unselected=allow_unselected_media,
            require_current_basis=require_current_basis,
        )
        if video_pair is None:
            return None
        frozen_video, current_video = video_pair
        raw_audio = presentation.get("narration_audio")
        audio_pair = (
            self._presentation_media_pair(
                raw_audio,
                episode=episode,
                resource_id=resource_id,
                resource_type="audio",
                allow_unselected=allow_unselected_media,
                require_current_basis=require_current_basis,
            )
            if raw_audio is not None
            else None
        )
        if (variant == USE_TTS) != (audio_pair is not None):
            return None
        frozen_audio, current_audio = audio_pair if audio_pair is not None else (None, None)
        frozen_preparation = self._persisted_speech_preparation(resource_id, subtitle, presentation)
        raw_audio_enabled = presentation.get("video")
        provider_audio_enabled = (
            raw_audio_enabled.get("audio_enabled") if isinstance(raw_audio_enabled, Mapping) else None
        )
        if frozen_preparation is None or not isinstance(provider_audio_enabled, bool):
            return None
        if frozen_video.evidence.basis.kind == UPLOADED_VIDEO_BASIS_KIND and provider_audio_enabled is not True:
            return None
        try:
            frozen = materialize_speech_presentation(
                frozen_preparation,
                variant=variant,
                video=frozen_video,
                narration_audio=frozen_audio,
                provider_audio_enabled=provider_audio_enabled,
                subtitle_sentences_prepared=True,
            )
        except TypeError, ValueError:
            return None
        frozen_presentation_basis = frozen.presentation_basis
        expected_presentation = {
            "episode": episode.episode,
            "resource_type": resource_type,
            "script_file": Path(episode.script_file).name,
            "subtitle_artifact_path": subtitle_path,
            "presentation_artifact_path": presentation_path,
            "persisted": True,
            **frozen.to_dict(),
        }
        legacy_transition = presentation.get("transition_to_next")
        if (
            isinstance(legacy_transition, str)
            and parse_project_schema_version(self.project) < PRESENTATION_WITHOUT_TRANSITION_SCHEMA_VERSION
        ):
            frozen_presentation_basis = build_legacy_transition_presentation_basis(
                frozen.presentation_basis, legacy_transition
            )
            expected_presentation["transition_to_next"] = legacy_transition
            expected_presentation["presentation_basis"] = ArtifactBasisDescriptor.from_basis(
                frozen_presentation_basis
            ).to_dict()
        if dict(subtitle) != frozen.subtitle_artifact_dict() or dict(presentation) != expected_presentation:
            return None

        current_subtitle: ArtifactBasis | None = None
        current_presentation: ArtifactBasis | None = None
        admission = admit_script_unit(episode.kind, item)
        if admission.allowed:
            try:
                current = materialize_speech_presentation(
                    admission.preparation,
                    variant=variant,
                    video=current_video,
                    narration_audio=current_audio,
                    provider_audio_enabled=provider_audio_enabled,
                )
            except TypeError, ValueError:
                pass
            else:
                current_subtitle = current.subtitle_basis
                current_presentation = current.presentation_basis
        elif self._records_gaps:
            try:
                current_subtitle = build_blocked_subtitle_basis(
                    admission.preparation,
                    variant=variant,
                    video=current_video.evidence,
                    narration_audio=current_audio.evidence if current_audio is not None else None,
                )
                current_presentation = build_presentation_basis(
                    variant=variant,
                    video=current_video.evidence,
                    subtitle=current_subtitle,
                    narration_audio=current_audio.evidence if current_audio is not None else None,
                    provider_audio_enabled=provider_audio_enabled,
                )
            except TypeError, ValueError:
                current_subtitle = current_presentation = None
        return PersistedPresentationProof(
            frozen=frozen,
            preparation=frozen_preparation,
            frozen_presentation_basis=frozen_presentation_basis,
            current_subtitle_basis=current_subtitle,
            current_presentation_basis=current_presentation,
            admitted=admission.allowed,
        )

    def _presentation_media_pair(
        self,
        raw: object,
        *,
        episode: EpisodeScriptInputs,
        resource_id: str,
        resource_type: str,
        allow_unselected: bool = False,
        require_current_basis: bool = True,
    ) -> tuple[PresentationMedia, PresentationMedia] | None:
        """Prove one selected media snapshot and expose frozen/current currency.

        ``allow_unselected`` 为真时也可核验非选中的历史版本：它的快照不在正式路径上，
        不比对正式文件字节，只核验快照本身与登记的内容摘要一致。
        """

        if not isinstance(raw, Mapping) or raw.get("selection") != "current":
            return None
        key = (
            ArtifactKey.episode_audio(episode.episode, resource_id)
            if resource_type == "audio"
            else ArtifactKey.episode_video(episode.episode, resource_id)
        )
        planned = self.entries.get(key)
        canonical = resource_relative_path(resource_type, resource_id)
        if (require_current_basis and planned is None) or (planned is not None and planned.artifact_path != canonical):
            return None
        proven_version = raw.get("version")
        if type(proven_version) is not int:
            return None
        cached_resource = self._selected_versions_cache.get((resource_type, resource_id))
        if (
            isinstance(cached_resource, Mapping)
            and cached_resource.get("current_version") == proven_version
            and any(
                isinstance(record, Mapping) and record.get("version") == proven_version
                for record in (cached_resource.get("versions") or ())
            )
        ):
            resource: object = cached_resource
        else:
            versions = self._load_versions(
                [(resource_type, resource_id)], proof_version=proven_version, selected_only=True
            )
            bucket = versions.get(resource_type)
            resource = bucket.get(resource_id) if isinstance(bucket, Mapping) else None
        selected_version = resource.get("current_version") if isinstance(resource, Mapping) else None
        records = resource.get("versions") if isinstance(resource, Mapping) else None
        if type(selected_version) is not int or not isinstance(records, list):
            return None
        unselected = proven_version != selected_version
        if unselected and not allow_unselected:
            return None
        selected = [
            record for record in records if isinstance(record, Mapping) and record.get("version") == proven_version
        ]
        if len(selected) != 1:
            return None
        record = selected[0]
        snapshot_path = record.get("file")
        if (
            not VersionManager.is_managed_snapshot_path(resource_type, snapshot_path)
            or raw.get("artifact_path") != snapshot_path
        ):
            return None
        snapshot = self._safe_present_path(cast(str, snapshot_path))
        artifact = self._safe_present_path(canonical) if not unselected else None
        if snapshot is None or (not unselected and artifact is None):
            return None
        try:
            content_digest = prefixed_sha256_file(snapshot)
            if artifact is not None and (
                snapshot.samefile(artifact) or prefixed_sha256_file(artifact) != content_digest
            ):
                return None
            embedded_basis = ArtifactBasisDescriptor.from_dict(raw.get("basis"))
            if is_uploaded_video_version(resource_type, record):
                expected_basis = ArtifactBasisDescriptor.from_basis(
                    uploaded_video_version_basis(record, snapshot_digest=unprefixed(content_digest))
                )
            else:
                target = parse_typed_media_version_target(resource_type, record)
                if (
                    target.episode != episode.episode
                    or normalize_script_binding(target.script_file) != episode.script_file
                ):
                    return None
                expected_basis = target.basis
            if embedded_basis != expected_basis:
                return None
            evidence = SelectedMediaEvidence(
                basis=embedded_basis,
                content_digest=cast(str, raw.get("content_digest")),
                actual_duration_seconds=cast(float, raw.get("actual_duration_seconds")),
            )
        except OSError, TypeError, ValueError:
            return None
        if evidence.content_digest != content_digest:
            return None
        frozen_currency = raw.get("currency")
        if frozen_currency not in {"current", "stale"}:
            return None
        frozen = PresentationMedia(
            artifact_path=cast(str, snapshot_path),
            version=proven_version,
            selection="current",
            currency=cast(Any, frozen_currency),
            evidence=evidence,
        )
        current = PresentationMedia(
            artifact_path=frozen.artifact_path,
            version=frozen.version,
            selection=frozen.selection,
            currency="current" if planned is not None and planned.basis_digest == embedded_basis.digest else "stale",
            evidence=evidence,
        )
        return frozen, current

    @staticmethod
    def _persisted_speech_preparation(
        resource_id: str,
        subtitle: Mapping[str, Any],
        presentation: Mapping[str, Any],
    ) -> SpeechPreparation | None:
        """Reconstruct only the speech facts actually frozen into subtitle cues."""

        raw_cues = subtitle.get("cues")
        if not isinstance(raw_cues, list):
            return None
        entries: list[SpeechInputUtterance] = []
        for index, cue in enumerate(raw_cues):
            if not isinstance(cue, Mapping):
                return None
            owner = cue.get("owner")
            text = cue.get("text")
            speaker = cue.get("speaker")
            if owner == "narrator":
                if speaker is not None:
                    return None
                speaker_required = False
            elif owner == "character":
                if not isinstance(speaker, str) or not speaker.strip():
                    return None
                speaker_required = True
            else:
                return None
            if not isinstance(text, str) or not text.strip():
                return None
            entries.append(
                SpeechInputUtterance(
                    text=text,
                    speaker=cast(str | None, speaker),
                    speaker_required=speaker_required,
                    location=SpeechFieldLocation(("cues", index)),
                )
            )
        preparation = SpeechComposition.prepare(SpeechUnitSnapshot(resource_id, tuple(entries)))
        mode = presentation.get("speech_mode")
        if preparation.problems or preparation.mode is None or preparation.mode.value != mode:
            return None
        return preparation

    def _read_optional_json_artifact(self, relative_path: str) -> Mapping[str, Any] | None:
        path = self._safe_present_path(relative_path)
        if path is None:
            return None
        try:
            raw = path.read_bytes()
            if self.runtime is None and self.dependencies.setdefault(path, raw) != raw:
                raise RuntimeError(f"artifact activation dependency changed during preflight: {path}")
            parsed = json.loads(raw.decode("utf-8"))
        except OSError, UnicodeDecodeError, ValueError:
            return None
        if not isinstance(parsed, Mapping):
            return None
        return cast(Mapping[str, Any], parsed)
