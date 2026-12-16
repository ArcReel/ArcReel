"""片场持久化。写操作由调用方持有剧本锁和项目锁，加入项目写入日志。"""

from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from lib.director.composition import Digest, composition_scene_path
from lib.director.scene import DirectorScene, scene_digest
from lib.infra.api_errors import ConflictError, NotFoundError, UnprocessableError
from lib.infra.json_io import atomic_write_bytes, atomic_write_json
from lib.infra.path_safety import PathTraversalError, safe_join
from lib.script.script_skeleton import STORYBOARD_ITEM_ID_PATTERN


def managed_path(root: Path, relative: str) -> Path:
    try:
        path = safe_join(root, relative)
    except PathTraversalError as exc:
        raise ConflictError("director_snapshot_invalid") from exc
    if path != root.resolve() / relative:
        raise ConflictError("director_snapshot_invalid")
    return path


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    episode: int = Field(ge=1)
    resource_id: str
    binding_token: Digest
    revision: int = Field(ge=1)
    scene: DirectorScene
    last_applied_digest: Digest | None = None


class DirectorStore:
    def __init__(self, root: Path, episode: int, resource_id: str):
        if episode < 1 or len(resource_id) > 128 or not STORYBOARD_ITEM_ID_PATTERN.fullmatch(resource_id):
            raise UnprocessableError("director_unsupported")
        self.root = root
        self.episode = episode
        self.resource_id = resource_id
        self.path = managed_path(root, f"director/drafts/{episode}/{resource_id}.json")

    def binding_epoch(self) -> str:
        try:
            return managed_path(self.root, f"director/bindings/{self.episode}/{self.resource_id}").read_text("ascii")
        except FileNotFoundError:
            return ""

    def invalidate(self) -> None:
        """只换代，不删除旧草稿。回收站恢复或同名重建不能重用旧修订。"""
        path = managed_path(self.root, f"director/bindings/{self.episode}/{self.resource_id}")
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(path, uuid4().hex.encode("ascii"))

    @classmethod
    def invalidate_drafts(cls, root: Path, episode: int, removed: set[str] | None = None) -> None:
        """只对确有草稿的分镜换代；未使用导演台的项目无需创建旁路文件。"""
        directory = managed_path(root, f"director/drafts/{episode}")
        if not directory.is_dir():
            return
        keys = removed if removed is not None else (path.stem for path in directory.glob("*.json"))
        for key in keys:
            if len(key) <= 128 and STORYBOARD_ITEM_ID_PATTERN.fullmatch(key):
                store = cls(root, episode, key)
                if store.path.is_file():
                    store.invalidate()

    def read(self, token: str) -> Draft | None:
        try:
            draft = Draft.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            return None
        except ValueError as exc:
            raise ConflictError("director_snapshot_invalid") from exc
        if (draft.episode, draft.resource_id, draft.binding_token) != (self.episode, self.resource_id, token):
            return None
        return draft

    def write(self, draft: Draft) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.path, draft.model_dump(mode="json"))

    def read_snapshot(self, digest: str) -> DirectorScene:
        path = managed_path(self.root, composition_scene_path(digest))
        try:
            scene = DirectorScene.model_validate_json(path.read_bytes())
        except FileNotFoundError as exc:
            raise NotFoundError("director_snapshot_invalid") from exc
        except ValueError as exc:
            raise ConflictError("director_snapshot_invalid") from exc
        if scene_digest(scene) != digest:
            raise ConflictError("director_snapshot_invalid")
        return scene

    def publish_snapshot(self, scene: DirectorScene) -> None:
        digest = scene_digest(scene)
        path = managed_path(self.root, composition_scene_path(digest))
        if path.exists():
            self.read_snapshot(digest)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, scene.model_dump(mode="json"))
