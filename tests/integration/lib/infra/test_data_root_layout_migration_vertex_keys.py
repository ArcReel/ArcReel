"""数据根布局迁移入口：存量 Vertex 凭证迁移后收进数据根并照常可加载，旧位置被清空。"""

import json
import os
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.config.resolver import ConfigResolver
from lib.config.system_config import resolve_vertex_credentials_path
from lib.db.repositories.credential_repository import CredentialRepository
from lib.infra.app_data_dir import AppDataDirStore, set_app_data_dir_store
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.data_root_layout_migration import migrate_data_root_layout


@pytest.fixture
def deployed_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "deploy" / "projects"
    root.mkdir(parents=True)
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(root))
    set_app_data_dir_store(AppDataDirStore(root))
    return root


@pytest.fixture
def legacy_keys_dir(deployed_data_root: Path) -> Path:
    """旧布局的凭证目录：数据根的上一级（Docker 部署里是单独挂载的卷）。"""
    return deployed_data_root.parent / "vertex_keys"


def _write_service_account(path: Path, project_id: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"project_id": project_id}), encoding="utf-8")


def _project_id_in(path: Path) -> str:
    return json.loads(path.read_text(encoding="utf-8"))["project_id"]


def _is_emptied(directory: Path) -> bool:
    return not any(directory.iterdir())


async def _stored_vertex_credential(
    session_factory: async_sessionmaker[AsyncSession], *, recorded_name: str, recorded_dir: Path
) -> int:
    """登记一条旧布局下的凭证：记录上存着凭证文件的绝对路径。"""
    async with session_factory() as session:
        repo = CredentialRepository(session)
        cred = await repo.create(provider="gemini-vertex", name="Vertex")
        await repo.update(cred.id, credentials_path=str(recorded_dir / recorded_name.format(id=cred.id)))
        await repo.activate(cred.id, "gemini-vertex")
        await session.commit()
        return cred.id


async def _existing_legacy_credential(session_factory: async_sessionmaker[AsyncSession], legacy_keys_dir: Path) -> int:
    cred_id = await _stored_vertex_credential(
        session_factory, recorded_name="vertex_cred_{id}.json", recorded_dir=legacy_keys_dir
    )
    _write_service_account(legacy_keys_dir / f"vertex_cred_{cred_id}.json", "existing")
    return cred_id


async def _loaded_credential(session_factory: async_sessionmaker[AsyncSession]) -> tuple[Path, str]:
    config = await ConfigResolver(session_factory).provider_config("gemini-vertex")
    path = Path(config["credentials_path"])
    return path, _project_id_in(path)


@pytest.mark.parametrize(
    "recorded_in",
    [
        pytest.param("legacy", id="recorded-path-is-legacy-location"),
        pytest.param("container", id="recorded-path-is-stale-container-path"),
    ],
)
async def test_existing_credential_loads_from_data_root_after_migration(
    tmp_path: Path,
    deployed_data_root: Path,
    legacy_keys_dir: Path,
    session_factory: async_sessionmaker[AsyncSession],
    recorded_in: str,
) -> None:
    recorded_dir = legacy_keys_dir if recorded_in == "legacy" else tmp_path / "app" / "vertex_keys"
    cred_id = await _stored_vertex_credential(
        session_factory, recorded_name="vertex_cred_{id}.json", recorded_dir=recorded_dir
    )
    _write_service_account(legacy_keys_dir / f"vertex_cred_{cred_id}.json", "existing")

    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)

    path, project_id = await _loaded_credential(session_factory)
    assert project_id == "existing"
    assert path.is_relative_to(deployed_data_root)
    assert _is_emptied(legacy_keys_dir)


async def test_credential_recorded_outside_legacy_dir_is_copied_into_data_root_and_original_kept(
    tmp_path: Path, deployed_data_root: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    elsewhere = tmp_path / "elsewhere"
    await _stored_vertex_credential(session_factory, recorded_name="service-account.json", recorded_dir=elsewhere)
    _write_service_account(elsewhere / "service-account.json", "elsewhere")

    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)

    path, project_id = await _loaded_credential(session_factory)
    assert project_id == "elsewhere"
    assert path.is_relative_to(deployed_data_root)
    assert _project_id_in(elsewhere / "service-account.json") == "elsewhere"


async def test_legacy_file_sharing_a_name_with_a_recorded_file_elsewhere_moves_in_by_name(
    tmp_path: Path, deployed_data_root: Path, legacy_keys_dir: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    elsewhere = tmp_path / "elsewhere"
    await _stored_vertex_credential(session_factory, recorded_name="service-account.json", recorded_dir=elsewhere)
    _write_service_account(elsewhere / "service-account.json", "recorded")
    _write_service_account(legacy_keys_dir / "service-account.json", "unregistered")

    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)

    assert (await _loaded_credential(session_factory))[1] == "recorded"
    assert _project_id_in(DataRootLayout(deployed_data_root).vertex_keys_dir / "service-account.json") == "unregistered"
    assert _is_emptied(legacy_keys_dir)


async def test_unregistered_key_files_in_legacy_dir_move_into_data_root(
    deployed_data_root: Path, legacy_keys_dir: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    _write_service_account(legacy_keys_dir / "vertex_credentials.json", "dropped-in")

    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)

    found = resolve_vertex_credentials_path()
    assert found is not None
    assert found.is_relative_to(deployed_data_root)
    assert _project_id_in(found) == "dropped-in"
    assert _is_emptied(legacy_keys_dir)


async def test_rerunning_migration_keeps_credential_loadable(
    deployed_data_root: Path, legacy_keys_dir: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _existing_legacy_credential(session_factory, legacy_keys_dir)

    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)
    first = await _loaded_credential(session_factory)
    DataRootLayout(deployed_data_root).layout_migration_marker_path.unlink()
    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)

    assert await _loaded_credential(session_factory) == first


async def test_resumes_after_file_was_copied_but_source_and_record_were_not_cleared(
    deployed_data_root: Path, legacy_keys_dir: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    cred_id = await _existing_legacy_credential(session_factory, legacy_keys_dir)
    _write_service_account(DataRootLayout(deployed_data_root).vertex_credential_path(cred_id), "existing")

    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)

    path, project_id = await _loaded_credential(session_factory)
    assert project_id == "existing"
    assert path.is_relative_to(deployed_data_root)
    assert _is_emptied(legacy_keys_dir)


async def test_credential_whose_file_is_missing_stays_loadable_from_its_record_once_the_file_reappears(
    tmp_path: Path, deployed_data_root: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    unmounted = tmp_path / "unmounted"
    cred_id = await _stored_vertex_credential(
        session_factory, recorded_name="vertex_cred_{id}.json", recorded_dir=unmounted
    )

    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)
    recorded = unmounted / f"vertex_cred_{cred_id}.json"
    _write_service_account(recorded, "remounted")

    assert await _loaded_credential(session_factory) == (recorded, "remounted")


async def test_credentials_sharing_one_file_all_stay_loadable(
    deployed_data_root: Path, legacy_keys_dir: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    first = await _stored_vertex_credential(
        session_factory, recorded_name="vertex_credentials.json", recorded_dir=legacy_keys_dir
    )
    second = await _stored_vertex_credential(
        session_factory, recorded_name="vertex_credentials.json", recorded_dir=legacy_keys_dir
    )
    _write_service_account(legacy_keys_dir / "vertex_credentials.json", "shared")

    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)

    for cred_id in (first, second):
        async with session_factory() as session:
            await CredentialRepository(session).activate(cred_id, "gemini-vertex")
            await session.commit()
        path, project_id = await _loaded_credential(session_factory)
        assert project_id == "shared"
        assert path.is_relative_to(deployed_data_root)
    assert _is_emptied(legacy_keys_dir)


async def test_read_only_legacy_dir_does_not_block_migration(
    deployed_data_root: Path, legacy_keys_dir: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("需要 POSIX 权限位且非 root 才能让旧目录删不掉文件")
    await _existing_legacy_credential(session_factory, legacy_keys_dir)
    _write_service_account(legacy_keys_dir / "vertex_credentials.json", "dropped-in")
    os.chmod(legacy_keys_dir, 0o555)

    try:
        await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)
        DataRootLayout(deployed_data_root).layout_migration_marker_path.unlink()
        await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)
    finally:
        os.chmod(legacy_keys_dir, 0o755)

    path, project_id = await _loaded_credential(session_factory)
    assert project_id == "existing"
    assert path.is_relative_to(deployed_data_root)
    assert (
        _project_id_in(DataRootLayout(deployed_data_root).vertex_keys_dir / "vertex_credentials.json") == "dropped-in"
    )


async def test_conflicting_vertex_credentials_preserve_both_files_and_record_for_retry(
    deployed_data_root: Path, legacy_keys_dir: Path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    cred_id = await _stored_vertex_credential(
        session_factory, recorded_name="vertex_cred_{id}.json", recorded_dir=legacy_keys_dir
    )
    layout = DataRootLayout(deployed_data_root)
    target = layout.vertex_credential_path(cred_id)
    source = legacy_keys_dir / target.name
    _write_service_account(source, "legacy")
    _write_service_account(target, "restored")

    with pytest.raises(FileExistsError):
        await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)

    assert _project_id_in(source) == "legacy"
    assert _project_id_in(target) == "restored"
    assert not layout.layout_migration_marker_path.exists()
    async with session_factory() as session:
        row = await CredentialRepository(session).get_by_id(cred_id)
        assert row
        assert row.credentials_path == str(source)

    target.unlink()
    await migrate_data_root_layout(deployed_data_root, session_factory=session_factory)
    assert await _loaded_credential(session_factory) == (target, "legacy")
