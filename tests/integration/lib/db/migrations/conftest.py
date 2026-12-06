"""迁移测试的共享 alembic 配置。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from alembic.config import Config

from tests.integration.lib.db.migrations.snapshot_cache import MigrationSnapshotCache, make_alembic_config

_PROJECT_ROOT = Path(__file__).resolve().parents[5]


@pytest.fixture
def migration_revisions() -> Callable[[str], tuple[str, str]]:
    """按文件名 glob 取出某个迁移脚本的 ``(revision, down_revision)``。

    用例据此把「升到父版本 → 造数据 → 升到本版本」串起来，而不写死 revision 串——迁移脚本
    重排或补票时，写死的 id 会静默指向另一条迁移。
    """

    def _revisions(filename_glob: str) -> tuple[str, str]:
        matches = list((_PROJECT_ROOT / "alembic" / "versions").glob(filename_glob))
        assert len(matches) == 1, f"{filename_glob} 匹配到 {len(matches)} 个迁移文件，期望 1"
        revision: str | None = None
        down_revision: str | None = None
        for line in matches[0].read_text(encoding="utf-8").splitlines():
            if line.startswith("revision: str ="):
                revision = line.split("=")[1].strip().strip('"').strip("'")
            elif line.startswith("down_revision:"):
                down_revision = line.split("=")[1].strip().strip('"').strip("'")
        if not revision or not down_revision:
            raise RuntimeError(f"未在 {matches[0].name} 中找到 revision / down_revision")
        return revision, down_revision

    return _revisions


@pytest.fixture(scope="session")
def _migration_snapshot_cache(tmp_path_factory: pytest.TempPathFactory) -> MigrationSnapshotCache:
    """每个 pytest / xdist worker 独占的 Alembic 起点快照缓存。"""
    return MigrationSnapshotCache(tmp_path_factory.mktemp("alembic_snapshots"))


@pytest.fixture
def alembic_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _migration_snapshot_cache: MigrationSnapshotCache,
) -> Callable[[str], tuple[Config, Path]]:
    """按目标 revision 返回独占临时 SQLite 库副本与指向它的 Alembic Config。

    从 worker 级只读祖先快照复制后即可直接执行本用例的数据准备、目标升级或降级断言，
    无需每条用例从空库重跑完整历史迁移链。由于 ``alembic/env.py`` 通过进程级
    ``DATABASE_URL`` 定位目标库，同一用例仅允许调用一次，防止旧 Config 静默操作新副本。
    """
    checked_out = False

    def _checkout(target_revision: str) -> tuple[Config, Path]:
        nonlocal checked_out
        if checked_out:
            raise RuntimeError(
                "alembic_at 只能在同一用例中调用一次（alembic/env.py 经进程级 DATABASE_URL 定位库）；"
                "需要多份副本时请直接使用 MigrationSnapshotCache。"
            )
        checked_out = True
        db_path = tmp_path / "test.db"
        _migration_snapshot_cache.copy_to(target_revision, db_path)
        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
        return make_alembic_config(), db_path

    return _checkout


@pytest.fixture
def alembic_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Config, Path]:
    """指向仓库 alembic 脚本的 Config，与本用例独占的空临时 sqlite 库路径。

    库位置经 ``DATABASE_URL`` 传给 ``env.py``。仅用于需要从真实空库起步的场景；
    常规迁移测试应使用 ``alembic_at`` 复用 worker 级祖先快照。
    """
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    return make_alembic_config(), db_path
