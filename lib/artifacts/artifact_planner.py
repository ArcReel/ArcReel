"""从项目规范状态投影产物目标态的门面。"""

import json
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, cast

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactManifestError,
)
from lib.artifacts.input_gap import GAP_TOLERANT_BASIS_SCHEMA_VERSION
from lib.artifacts.media_artifact_currency import (
    CURRENT_AUDIO_RULES,
    AudioBasisRules,
    VideoDurationOverride,
)
from lib.artifacts.planner_context import (
    _ACTIVATION_SCHEMA_VERSIONS,
    ARTIFACT_MANIFEST_SCHEMA_VERSION,
    ArtifactTargetStatePlan,
    EpisodeScriptInputs,
    RuntimePlanningContext,
    SharedVersionMetadata,
    control_file_names,
    episode_scope_for_key,
    inspect_registered_media,
    normalize_script_binding,
    selected_media_record,
)
from lib.artifacts.planner_media import MediaAndPresentationPlannerMixin
from lib.artifacts.visual_artifact_provenance import visual_file_digest
from lib.project.project_migration_failure import ProjectMigrationError
from lib.project.project_schema import parse_project_schema_version, project_schema_is_current


class TargetStatePlanner(MediaAndPresentationPlannerMixin):
    """将项目规范状态投影为完整的产物目标态规划。"""

    def plan(self) -> ArtifactTargetStatePlan:
        schema = parse_project_schema_version(self.project)
        if schema not in _ACTIVATION_SCHEMA_VERSIONS:
            raise ValueError(
                f"artifact activation requires schema in {sorted(_ACTIVATION_SCHEMA_VERSIONS)}, got {schema!r}"
            )

        self._activation_mode = True
        try:
            self.adapter.get_entry(ArtifactKey.episode_script(1))
            script_records = control_file_names(self.project_dir / "scripts")
            self.load_episodes()
            self._plan_assets()
            self._plan_script_plans()
            self._plan_structured_content()
            self._plan_grids()
            self._plan_storyboards()
            self._plan_typed_media()
            self._plan_persisted_presentations()
            self._plan_bgm()
        except ProjectMigrationError:
            raise
        except (ArtifactManifestError, ValueError) as exc:
            raise ProjectMigrationError(str(exc), file="project.json") from exc
        return ArtifactTargetStatePlan(
            entries=dict(self.entries),
            formal_paths=dict(self.formal_paths),
            unselected_media_formal_paths=dict(self.unselected_media_formal_paths),
            project=dict(self.project),
            project_bytes=self.project_bytes,
            absent_paths=frozenset(self.absent_paths),
            grid_records=self.grid_records,
            script_records=script_records,
            dependency_bytes=dict(self.dependencies),
            dependency_digests=dict(self.dependency_digests),
            script_paths=tuple(self.script_paths),
            skipped=tuple(self.skipped),
        )

    def project_registered_entries(self, keys: Collection[ArtifactKey]) -> dict[ArtifactKey, ArtifactManifestEntry]:
        """Project the requested manifest keys under this planner's schema and rules."""
        for key in keys:
            self._plan_key(key)
        return {key: self.entries[key] for key in keys if key in self.entries}

    def resolve_key(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        """Resolve one post-commit target through the same canonical planner."""

        if not project_schema_is_current(self.project):
            raise ProjectMigrationError("Artifact Manifest is not activated for this project schema")
        self._plan_key(key)
        return self.entries.get(key)

    def resolve_basis(self, key: ArtifactKey) -> ArtifactBasis | None:
        """Resolve one canonical basis without requiring its formal output yet."""

        if not project_schema_is_current(self.project):
            raise ProjectMigrationError("Artifact Manifest is not activated for this project schema")
        self._plan_key(key)
        return self.bases.get(key)

    def _plan_key(self, key: ArtifactKey) -> None:
        """Run the canonical planning slice shared by target and basis resolution."""

        if key in self._resolved_keys:
            return
        kind = key.kind.value
        if kind == "asset-sheet":
            self._plan_asset_key(key)
        elif kind == "episode-script-plan":
            self.load_episode_bindings()
            episode_number = cast(int, key.components[0])
            binding = next((candidate for candidate in self.bindings if candidate.episode == episode_number), None)
            if binding is not None:
                self._plan_one_script_plan(binding)
        elif kind == "episode-script":
            self.load_episodes()
            self._plan_structured_content()
        elif kind == "episode-grid":
            self.load_episodes()
            self._plan_grids(str(key.components[1]))
        elif kind == "episode-storyboard":
            self.load_episodes()
            self._plan_storyboards(str(key.components[1]))
        elif kind in {"episode-video", "episode-audio"}:
            self.load_episodes()
            self._plan_typed_media(str(key.components[1]), kind)
        elif kind in {"episode-subtitle", "episode-presentation"}:
            self.load_episodes()
            self._plan_persisted_presentations(str(key.components[1]))
        elif kind == "episode-final-cut":
            self.load_episodes()
            self._plan_final_cut(key)
        elif kind == "episode-jianying-draft":
            self.load_episodes()
            self._plan_jianying_draft(key)
        elif kind == "project-bgm":
            self._plan_bgm()
        self._resolved_keys.add(key)


def plan_artifact_target_state(
    project_dir: Path,
    *,
    audio_rules: AudioBasisRules = CURRENT_AUDIO_RULES,
    duration_override: VideoDurationOverride | None = None,
    pending_renames: Mapping[str, str] | None = None,
) -> ArtifactTargetStatePlan:
    """Perform the complete read-only activation preflight.

    ``pending_renames``（规范相对路径 → 当前落盘相对路径）供 schema 迁移使用：迁移在同一步里
    把输入改名到规范路径，预检必须在改名落盘之前完成，因而按旧名读取、按规范路径记录。计划
    里的依赖路径与产物路径因此都是提交时刻的事实，激活的稳定性闸门可直接复用。
    """

    return TargetStatePlanner(
        project_dir, audio_rules=audio_rules, duration_override=duration_override, pending_renames=pending_renames
    ).plan()


def plan_artifact_target_state_by_gap_rule(
    project_dir: Path,
    project: Mapping[str, Any],
    *,
    record_gaps: bool,
    audio_rules: AudioBasisRules = CURRENT_AUDIO_RULES,
) -> ArtifactTargetStatePlan:
    """按指定的缺口口径规划一次完整目标态，不必先落盘。

    ``record_gaps`` 为假时按 schema 17 的口径（有生成缺口即投影不出、不登记），为真时按 schema 18
    的口径（缺口记为缺席、照常登记，``docs/adr/0098``）。两次规划的差集就是因缺口被跳过、现在
    可以补录的产物，见 :func:`gap_backfill_entries`。
    """

    schema_version = GAP_TOLERANT_BASIS_SCHEMA_VERSION - (0 if record_gaps else 1)
    project_bytes = json.dumps({**project, "schema_version": schema_version}, ensure_ascii=False).encode("utf-8")
    return TargetStatePlanner(project_dir, audio_rules=audio_rules, project_bytes=project_bytes).plan()


def gap_backfill_entries(
    stored: Mapping[ArtifactKey, ArtifactManifestEntry],
    before: Mapping[ArtifactKey, ArtifactManifestEntry],
    after: Mapping[ArtifactKey, ArtifactManifestEntry],
) -> dict[ArtifactKey, ArtifactManifestEntry]:
    """缺口即不登记的口径下规划不出（``before``）、缺口记为缺席后规划得出（``after``）、清单里也没有的条目。

    改前就有目标却不在清单里的，是出于别的原因撤下的登记，不在这里补回；已登记条目一律不动。
    """

    return {key: entry for key, entry in after.items() if key not in before and key not in stored}


__all__ = [
    "ARTIFACT_MANIFEST_SCHEMA_VERSION",
    "ArtifactTargetStatePlan",
    "EpisodeScriptInputs",
    "RuntimePlanningContext",
    "SharedVersionMetadata",
    "TargetStatePlanner",
    "control_file_names",
    "episode_scope_for_key",
    "gap_backfill_entries",
    "inspect_registered_media",
    "normalize_script_binding",
    "plan_artifact_target_state",
    "plan_artifact_target_state_by_gap_rule",
    "selected_media_record",
    "visual_file_digest",
]
