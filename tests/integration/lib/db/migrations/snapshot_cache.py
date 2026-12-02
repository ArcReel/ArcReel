"""Worker 级 Alembic 迁移起点快照缓存。

沿迁移链查找目标 revision 最近的已缓存只读祖先快照，复制后仅向前补跑差值步数并缓存
沿途每个新快照，使全套迁移测试的前置历史迁移步数保持线性（每条迁移步每个 worker
最多运行一次），定向运行早期迁移时只构建到所需版本。
"""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command

_PROJECT_ROOT = Path(__file__).resolve().parents[5]


def make_alembic_config() -> Config:
    """构造指向仓库 alembic 脚本的 Config。

    刻意空构造而不传 ``alembic.ini``：``env.py`` 在 ``config_file_name`` 为 None 时
    跳过 ``fileConfig()``，避免重置 root logger 并清掉 pytest caplog 的 handler。
    """
    cfg = Config()
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    return cfg


class MigrationSnapshotCache:
    """按 Alembic 祖先链增量构建与复用只读 SQLite 起点快照。"""

    def __init__(
        self,
        cache_dir: Path,
        *,
        upgrade_fn: Callable[[Config, str], None] = command.upgrade,
    ) -> None:
        self._root = cache_dir
        self._root.mkdir(parents=True, exist_ok=True)
        self._upgrade_fn = upgrade_fn
        self._script = ScriptDirectory.from_config(make_alembic_config())
        self._snapshots: dict[str, Path] = {}

    def ensure_snapshot(self, target_revision: str) -> Path:
        """返回 ``target_revision`` 对应的只读快照路径；缺失时仅从最近已缓存祖先向前补跑。"""
        resolved = self._resolve_revision(target_revision)
        base_snapshot, steps = self._plan_from_nearest_ancestor(resolved)
        if not steps:
            assert base_snapshot is not None
            return base_snapshot

        staging_path = self._root / f"_staging_{uuid.uuid4().hex}.db"
        if base_snapshot is not None:
            shutil.copyfile(base_snapshot, staging_path)

        previous_url = os.environ.get("DATABASE_URL")
        cfg = make_alembic_config()
        try:
            os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{staging_path}"
            for step_rev in steps:
                self._upgrade_fn(cfg, step_rev)
                snapshot_path = self._root / f"{step_rev}.db"
                tmp_snap = self._root / f".{step_rev}.{uuid.uuid4().hex}.tmp"
                shutil.copyfile(staging_path, tmp_snap)
                tmp_snap.replace(snapshot_path)
                self._snapshots[step_rev] = snapshot_path
        finally:
            if previous_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previous_url
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(f"{staging_path}{suffix}").unlink(missing_ok=True)

        return self._snapshots[resolved]

    def copy_to(self, target_revision: str, destination: Path) -> Path:
        """确保快照就绪，并复制出一份独占可写 SQLite 文件到 ``destination``。"""
        snapshot_path = self.ensure_snapshot(target_revision)
        shutil.copyfile(snapshot_path, destination)
        return destination

    def _resolve_revision(self, target_revision: str) -> str:
        resolved = self._script.as_revision_number(target_revision)
        if not isinstance(resolved, str):
            raise ValueError(f"Unsupported multi-head or base revision target: {target_revision!r}")
        return resolved

    def _plan_from_nearest_ancestor(self, target_rev: str) -> tuple[Path | None, list[str]]:
        pending_reversed: list[str] = []
        cursor = self._script.get_revision(target_rev)
        while True:
            if cursor.revision in self._snapshots:
                pending_reversed.reverse()
                return self._snapshots[cursor.revision], pending_reversed
            pending_reversed.append(cursor.revision)
            down = cursor.down_revision
            if down is None:
                break
            if isinstance(down, tuple):
                return None, [target_rev]
            cursor = self._script.get_revision(down)
        pending_reversed.reverse()
        return None, pending_reversed
