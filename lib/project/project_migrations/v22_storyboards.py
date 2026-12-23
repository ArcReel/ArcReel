"""规整分镜图文件与选中快照，只有能用旧输入复算的登记才平移生成依据。"""

import shutil
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from PIL import Image

from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.generation_input import (
    AssembledReference,
    InputObservation,
    StoryboardImageInput,
    project_input_observation,
    storyboard_image_input,
)
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.version_manager import InstalledVersionCommit, VersionManager
from lib.artifacts.visual_artifact_provenance import VisualReference
from lib.infra.content_digest import sha256_file
from lib.infra.json_io import atomic_write_bytes
from lib.project.project_migrations.backups import ensure_versioned_backup
from lib.project.resource_paths import resource_relative_path
from lib.script.item_ids import ITEM_ID_RE
from lib.script.script_models import get_generated_assets
from lib.script.storyboard_sequence import get_storyboard_items


def _legacy_basis(assembled: StoryboardImageInput, previous: AssembledReference | None) -> ArtifactBasis:
    if previous is not None:
        refs = list(assembled.references)
        # 补充素材在旧版前镜之后装配，按路径保留首次出现。
        index = next((i for i, ref in enumerate(refs) if ref.visual.logical_type == "material"), len(refs))
        if all(ref.artifact_path != previous.artifact_path for ref in refs[:index]):
            refs[index:] = [previous, *(ref for ref in refs[index:] if ref.artifact_path != previous.artifact_path)]
            assembled = replace(assembled, references=tuple(refs))

    prompt = assembled.semantics.image_prompt
    if not isinstance(prompt, dict):
        return assembled.expected_basis()

    # v0.40.0 仅替换 scene 里的资产指认，composition 保留结构。
    scene = replace(assembled.semantics, image_prompt=prompt.get("scene"))
    basis = replace(assembled, semantics=scene).expected_basis()
    inputs = basis.to_evidence_dict()["inputs"]
    assert isinstance(inputs, dict)
    composition = prompt.get("composition")
    if not isinstance(composition, dict):
        composition = {}
    inputs["image_prompt"] = {
        "scene": inputs["image_prompt"],
        "composition": {
            "shot_type": str(composition.get("shot_type") or "Medium Shot"),
            "lighting": str(composition.get("lighting") or ""),
            "ambiance": str(composition.get("ambiance") or ""),
        },
    }
    inputs["style"] = scene.style
    return ArtifactBasis(basis.kind, kind_version=basis.kind_version, inputs=inputs)


def _previous_reference(
    observation: InputObservation, episode: int, previous: dict, field: str
) -> AssembledReference | None:
    previous_id = previous.get(field)
    path = get_generated_assets(previous).get("storyboard_image")
    if not isinstance(previous_id, str) or not previous_id or not isinstance(path, str) or not path:
        return None
    entry = observation.registered(ArtifactKey.episode_storyboard(episode, previous_id))
    observed = observation.observe(path)
    if entry is None or observed is None or observed.artifact_path != entry.artifact_path:
        return None
    return AssembledReference(
        VisualReference(observed.path, "previous_storyboard", "storyboard", previous_id), observed.artifact_path
    )


def current_storyboards(
    root: Path, project: dict[str, Any], episode: int, script: dict[str, Any]
) -> dict[ArtifactKey, ArtifactManifestEntry]:
    if project.get("generation_mode") != "storyboard" or not (root / MANIFEST_FILENAME).is_file():
        return {}
    observation = project_input_observation(root)
    items, field, *_ = get_storyboard_items(script)
    current = {}
    for index, item in enumerate(items):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get(field), str)
            or not item[field]
            or item.get("needs_replan")
        ):
            continue
        assets = get_generated_assets(item)
        if (
            not assets.get("storyboard_image")
            or assets.get("grid_id") is not None
            or assets.get("grid_cell_index") is not None
        ):
            continue
        key = ArtifactKey.episode_storyboard(episode, item[field])
        entry = observation.registered(key)
        if entry is None or entry.artifact_path != assets["storyboard_image"]:
            continue
        try:
            previous = None
            if index and not item.get("segment_break") and isinstance(items[index - 1], dict):
                previous = _previous_reference(observation, episode, items[index - 1], field)
            if previous is None and not isinstance(item.get("image_prompt"), dict):
                continue
            assembled = storyboard_image_input(
                project, script, episode=episode, resource_id=item[field], observation=observation, item_index=index
            )
            if _legacy_basis(assembled, previous).digest != entry.basis_digest:
                continue
        except OSError, TypeError, ValueError:
            continue
        current[key] = entry
    return current


def reanchor_storyboards(root: Path, current: dict[ArtifactKey, ArtifactManifestEntry], version: int) -> None:
    from lib.artifacts.artifact_planner import TargetStatePlanner

    if not current:
        return
    after = {}
    for episode in {int(key.components[0]) for key in current}:
        keys = [key for key in current if key.components[0] == episode]
        after.update(TargetStatePlanner(root, episode_scope=episode).project_registered_entries(keys))
    replacements = {
        key: replace(entry, basis_digest=target.basis_digest)
        for key, entry in current.items()
        if (target := after.get(key)) and target.artifact_path == entry.artifact_path and target != entry
    }
    if not replacements:
        return
    ensure_versioned_backup(root / MANIFEST_FILENAME, version)
    if not ProjectArtifactManifestAdapter(root).replace_entries_if_matches_atomically(
        expected=current, replacements=replacements
    ):
        raise ValueError("storyboard claims changed during upgrade")


class StoryboardFiles:
    """在旧正式稿上核对镜号和字节，只为可证明归属的分镜图补齐剪辑所需的文件。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.history = SQLiteHistory(root)
        self.manifest = ProjectArtifactManifestAdapter(root)
        self.entries = self.manifest.snapshot_entries()
        self.owners = {entry.artifact_path: key for key, entry in self.entries.items()}
        self.copies: dict[Path, Path] = {}
        self.commits: list[InstalledVersionCommit] = []
        self.moved: dict[ArtifactKey, ArtifactManifestEntry] = {}

    def prepare(self, episode: int, script: dict[str, Any]) -> bool:
        # 回收站结构快照不携带活动历史库，不能为它另造一份历史。
        if not self.history.is_enabled():
            return False
        for directory in (self.root / "versions", self.root / "versions/storyboards"):
            if directory.is_symlink() or directory.is_junction():
                raise ValueError("unexpected storyboard history link")
        items, field, *_ = get_storyboard_items(script)
        ids = Counter(item[field] for item in items if isinstance(item, dict) and isinstance(item.get(field), str))
        selected = self.history.selected_resources(("storyboards", sid) for sid in ids).get("storyboards", {})
        changed = False
        for item in items:
            if not isinstance(item, dict) or not isinstance(sid := item.get(field), str):
                continue
            identity = ITEM_ID_RE.fullmatch(sid)
            if ids[sid] != 1 or not identity or not sid.startswith(f"E{episode}S") or not int(identity[3]):
                continue
            assets = get_generated_assets(item)
            original = assets.get("storyboard_image")
            formal = resource_relative_path("storyboards", sid)
            if original not in (formal, f"storyboards/{sid}.png", f"storyboards/scene_{sid}_first.png"):
                continue
            history = selected.get(sid, {})
            record = next(iter(history.get("versions", [])), None)
            snapshot = None
            if record:
                snapshot = VersionManager.resolve_snapshot_path(self.root, "storyboards", record.get("file"))
                if original == formal and snapshot.is_file():
                    continue
            source = self.root / original
            target = self.root / formal
            if not self._readable(source):
                continue
            key = ArtifactKey.episode_storyboard(episode, sid)
            entry = self.entries.get(key)
            if (entry and entry.artifact_path != original) or any(
                self.owners.get(path, key) != key for path in (original, formal)
            ):
                raise ValueError(f"conflicting storyboard claim: {sid}")
            if target.is_symlink() or (
                source != target and target.exists() and sha256_file(target) != sha256_file(source)
            ):
                raise ValueError(f"conflicting storyboard file: {sid}")
            if record and snapshot:
                self._check_snapshot(sid, source, snapshot, record)
            elif history.get("current_version"):
                raise ValueError(f"missing selected storyboard record: {sid}")
            else:
                self.commits.append(InstalledVersionCommit("storyboards", sid, "", target, {}))
            if source != target:
                if not target.exists():
                    self.copies[target] = source
                assets["storyboard_image"] = formal
                changed = True
                if entry:
                    self.moved[key] = replace(entry, artifact_path=formal)
        return changed

    def _check_snapshot(self, sid: str, source: Path, snapshot: Path, record: dict[str, Any]) -> None:
        digest = sha256_file(source)
        if (
            not snapshot.name.startswith(f"{sid}_v")
            or snapshot.is_symlink()
            or self.history.lookup(file=record["file"]) != [("storyboards", sid)]
            or record.get("content_digest", digest) != digest
        ):
            raise ValueError(f"conflicting storyboard snapshot: {sid}")
        if snapshot.is_file():
            if sha256_file(snapshot) != digest:
                raise ValueError(f"conflicting storyboard snapshot: {sid}")
        elif record.get("content_digest") == digest:
            # 只有记录的摘要能证明缺失快照的字节，不能用当前文件猜测历史内容。
            self.copies[snapshot] = source
        else:
            raise ValueError(f"missing storyboard snapshot: {sid}")

    @staticmethod
    def _readable(source: Path) -> bool:
        if source.is_symlink() or source.parent.is_symlink() or source.parent.is_junction() or not source.is_file():
            return False
        try:
            with Image.open(source, formats=["PNG"]) as image:
                image.load()
        except OSError, ValueError, Image.DecompressionBombError:
            return False
        return True

    def apply(self, version: int, current: dict[ArtifactKey, ArtifactManifestEntry]) -> None:
        for target, source in self.copies.items():
            target.parent.mkdir(exist_ok=True)
            atomic_write_bytes(target, source.read_bytes())
            shutil.copystat(source, target)
        VersionManager(self.root).commit_installed_versions(self.commits, record_activity=False)
        if self.moved:
            ensure_versioned_backup(self.root / MANIFEST_FILENAME, version)
            if not self.manifest.replace_entries_if_matches_atomically(
                expected={key: self.entries[key] for key in self.moved}, replacements=self.moved
            ):
                raise ValueError("storyboard claims changed during upgrade")
            for key in current.keys() & self.moved.keys():
                current[key] = self.moved[key]
