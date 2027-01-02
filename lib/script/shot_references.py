"""同项目镜头引用。上一镜只在编辑时解析，正式脚本始终保存集 ID 与镜号。"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from lib.episode.episode_ids import find_ledger_entry
from lib.infra.json_io import load_json_or_none
from lib.project.project_store import ProjectStore
from lib.script.script_models import ShotReference
from lib.script.storyboard_sequence import get_storyboard_items


class ShotReferenceError(ValueError):
    def __init__(self, code: str, shot_id: str):
        self.code = code
        self.shot_id = shot_id
        super().__init__(f"{code}: {shot_id}")


def _index(script: dict) -> dict[str, dict]:
    items, key, *_ = get_storyboard_items(script)
    return {row[key]: row for row in items if row.get(key)}


class ShotReferences:
    def __init__(self, project: Mapping[str, Any], directory: Path, script: dict):
        self.project = project
        self.directory = directory
        self.episodes = {script["episode"]: _index(script)}

    def _load(self, episode: int) -> dict[str, dict]:
        entry = find_ledger_entry(self.project, episode)
        file = entry.get("script_file") if entry else None
        path = ProjectStore.bound_script_path(self.directory, file) if isinstance(file, str) else None
        script = load_json_or_none(path) if path else None
        if not isinstance(script, dict) or script.get("episode") != episode:
            return {}
        return _index(script)

    def resolve(self, target: ShotReference) -> dict:
        """只消费直接引用的成图，沿更早的引用检查环（包括跨集的环）。"""
        seen: set[ShotReference] = set()
        current = target
        while True:
            if current in seen:
                raise ShotReferenceError("shot_reference_cycle", current.shot_id)
            seen.add(current)
            if current.episode not in self.episodes:
                self.episodes[current.episode] = self._load(current.episode)
            row = self.episodes[current.episode].get(current.shot_id)
            if current == target and row is None:
                raise ShotReferenceError("shot_reference_missing", current.shot_id)
            if not row or not (next_ref := row.get("shot_reference")):
                break
            current = ShotReference.model_validate(next_ref)
        return self.episodes[target.episode][target.shot_id]


def validate_shot_references(project: Mapping[str, Any], directory: Path, original: dict, candidate: dict) -> None:
    items, key, *_ = get_storyboard_items(candidate)
    previous = _index(original)
    changed = []
    for index, row in enumerate(items):
        ref = row.get("shot_reference")
        if ref is None or ref == previous.get(row[key], {}).get("shot_reference"):
            continue
        if ref == "previous":
            if not index:
                raise ShotReferenceError("shot_reference_no_previous", row[key])
            row["shot_reference"] = {"episode": candidate["episode"], "shot_id": items[index - 1][key]}
        changed.append(row)
    if changed:
        refs = ShotReferences(project, directory, candidate)
        for row in changed:
            try:
                refs.resolve(ShotReference.model_validate(row["shot_reference"]))
            except ShotReferenceError as exc:
                raise ShotReferenceError(exc.code, row[key]) from exc
            except ValueError as exc:
                raise ShotReferenceError("shot_reference_missing", row[key]) from exc
