"""GridManager: file-based CRUD for GridGeneration records."""

import json
import logging
import re
from collections.abc import Callable, Collection
from contextlib import contextmanager
from pathlib import Path

import portalocker

from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.infra.json_io import atomic_write_json
from lib.infra.path_safety import safe_join
from lib.project.project_activity import record_project_activity
from lib.script.grid.models import GridGeneration

logger = logging.getLogger(__name__)

_GRID_ID_RE = re.compile(r"grid_[0-9a-f]{12}")


class GridManager:
    """File-based CRUD for GridGeneration records, stored in {project}/grids/."""

    def __init__(self, project_path: Path):
        self._project_dir = Path(project_path)
        self._dir = self._project_dir / "grids"
        self._dir.mkdir(parents=True, exist_ok=True)

    def _path(self, grid_id: str, suffix: str = ".json") -> Path:
        """grids/ 下的记录路径。grid_id 来自 URL 路径参数，先卡格式白名单再过越界校验。

        用 ``fullmatch`` 而非 ``match()`` + ``$``：``$`` 会匹配字符串末尾换行符之前的
        位置，``grid_xxxxxxxxxxxx\\n`` 这类带尾随换行的输入能骗过 ``match()``，让换行符
        混入最终文件名。
        """
        if _GRID_ID_RE.fullmatch(grid_id) is None:
            raise ValueError(f"非法宫格 ID: {grid_id!r}")
        return safe_join(self._dir, f"{grid_id}{suffix}")

    def image_path(self, grid_id: str) -> Path:
        """grids/ 下的联合图路径。调用方一律经此取路径，不自行拼接，
        否则 ID 白名单与越界校验会被绕过。"""
        return self._path(grid_id, ".png")

    def save(self, grid: GridGeneration) -> None:
        """Write grid as JSON to {grid_id}.json."""
        path = self._path(grid.id)
        with self._record_lock(path):
            atomic_write_json(path, grid.to_dict())
        record_project_activity(self._project_dir)

    def restore_if_unchanged(self, *, expected: GridGeneration, prior: GridGeneration) -> None:
        """Restore the prior snapshot only while the record still matches the attempted write."""
        path = self._path(expected.id)
        with self._record_lock(path):
            if self._get_unlocked(path) != expected:
                return
            atomic_write_json(path, prior.to_dict())
        record_project_activity(self._project_dir)

    def get(self, grid_id: str) -> GridGeneration | None:
        """Read and return a GridGeneration by id, or None if not found."""
        path = self._path(grid_id)
        with self._record_lock(path):
            return self._get_unlocked(path)

    def update(
        self,
        grid_id: str,
        mutate: Callable[[GridGeneration], None],
        *,
        on_commit: Callable[[], None] | None = None,
        on_miss: Callable[[], None] | None = None,
        ignore_invalid: bool = False,
    ) -> GridGeneration | None:
        """Read, mutate, and save one record under its canonical file lock."""

        path = self._path(grid_id)
        with self._record_lock(path), formal_write_transaction(path):
            try:
                grid = self._get_unlocked(path)
            except Exception:
                if not ignore_invalid:
                    raise
                if on_miss is not None:
                    on_miss()
                return None
            if grid is None:
                if on_miss is not None:
                    on_miss()
                return None
            mutate(grid)
            atomic_write_json(path, grid.to_dict())
            if on_commit is not None:
                on_commit()
        record_project_activity(self._project_dir)
        return grid

    def update_formal(
        self,
        grid_id: str,
        mutate: Callable[[GridGeneration], None],
        *,
        on_commit: Callable[[], None] | None = None,
        on_miss: Callable[[], None] | None = None,
        ignore_invalid: bool = False,
    ) -> GridGeneration | None:
        """Commit a formal grid transition under project then record locks.

        The project lock keeps schema activation outside the complete record,
        selected-version, canonical-file, and Manifest transition supplied by
        ``on_commit``. Callers already inside a larger project transaction use
        :meth:`update` directly to avoid re-entering the process lock.
        """

        with project_metadata_lock(self._project_dir):
            return self.update(
                grid_id,
                mutate,
                on_commit=on_commit,
                on_miss=on_miss,
                ignore_invalid=ignore_invalid,
            )

    @staticmethod
    def _get_unlocked(path: Path) -> GridGeneration | None:
        if not path.exists():
            return None
        return GridGeneration.from_dict(json.loads(path.read_text(encoding="utf-8")))

    @staticmethod
    @contextmanager
    def _record_lock(path: Path):
        lock_path = path.parent / f".{path.name}.lock"
        lock_path.touch(exist_ok=True)
        with portalocker.Lock(lock_path, flags=portalocker.LOCK_EX):
            yield

    def move_to_trash(self, grid_id: str) -> bool:
        """把一条宫格记录连同联合图、版本历史与清单登记移进项目回收站；记录不在时返回 False。"""
        path = self._path(grid_id)
        with project_metadata_lock(self._project_dir), self._record_lock(path):
            if not path.exists():
                return False
            try:
                grid = self._get_unlocked(path)
            except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
                grid = None
            from lib.project.media_trash import trash_grid

            trash_grid(self._project_dir, grid_id, grid.episode if grid is not None else None)
        record_project_activity(self._project_dir)
        return True

    def list_all(self) -> list[GridGeneration]:
        """Return all grids sorted by created_at ascending."""
        grids = []
        for p in self._dir.glob("grid_*.json"):
            try:
                grids.append(GridGeneration.from_dict(json.loads(p.read_text(encoding="utf-8"))))
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning("Skipping invalid grid file %s: %s", p.name, e)
        return sorted(grids, key=lambda g: g.created_at)

    def cleanup_superseded(
        self,
        script_file: str,
        episode: int,
        scene_ids: set[str],
        *,
        regenerated: set[str] | None = None,
        abandoned: Collection[str] = (),
    ) -> int:
        """Delete finished grid records superseded by a regenerate within the group ``scene_ids``.

        A record is superseded when it belongs to the same script and episode, its
        ``scene_ids`` are a subset of the group, it overlaps ``regenerated`` (the grid
        being generated now; defaults to the whole group), and it is not still in
        flight (pending/generating). In-flight records are kept so the generation
        worker can still find its resource; ids in ``abandoned`` are records the
        caller has proven to have no active task left (cancelled, lost on restart,
        enqueue failed) and are cleaned up like finished ones. Records of other chunks in the same group
        that the regenerate does not touch are kept; a record spanning the regenerated
        chunk and an untouched one is obsolete under the current chunk plan and goes.

        This is the single cleanup rule shared by the HTTP route and the Agent tool so
        both regenerate paths stop accumulating stale grid generations.

        Superseded records go to the project trash. Returns the number of removed records.
        """
        touched = scene_ids if regenerated is None else regenerated
        deleted = 0
        for old in self.list_all():
            if (
                old.script_file == script_file
                and old.episode == episode
                and (old.status not in ("pending", "generating") or old.id in abandoned)
                and old.scene_ids
                and set(old.scene_ids) <= scene_ids
                and not touched.isdisjoint(old.scene_ids)
            ) and self.move_to_trash(old.id):
                deleted += 1
        return deleted
