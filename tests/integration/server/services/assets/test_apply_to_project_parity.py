"""全局资产库 apply_to_project HTTP 与 MCP 双入口一致性集成测试。

通过同一真实项目目录与真实 SQLite 数据库，成对验证 HTTP (`POST /api/v1/assets/apply-to-project`)
与 MCP (`APPLY_GLOBAL_ASSETS`) 在同名冲突、部分成功、版本登记与失败回滚四类核心契约上完全一致。
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx2
import pytest
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.db.base import DEFAULT_USER_ID
from lib.generation.generation_queue import GenerationQueue
from lib.project.asset_derivatives import derivative_artifact_key, derivative_sheet_relative_path
from lib.project.asset_types import DERIVATIVES_FIELD
from lib.project.project_manager import ProjectManager
from server.agent_toolset.declaration import invoke_declaration
from server.agent_toolset.global_asset_library import (
    APPLY_GLOBAL_ASSETS,
    SAVE_ASSET_TO_GLOBAL_LIBRARY,
)
from server.http.error_handlers import register_error_handlers
from server.mcp.remote_mcp import ArcApiKeyVerifier, build_remote_mcp_server, mount_remote_mcp, remote_mcp_app
from server.routers.assets import assets as assets_router
from server.services.assets import global_library
from server.services.currency.upload_finalize import install_manual_asset_sheet_upload
from server.services.runtime import CallerContext, ProjectScope, Services
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.factories import read_version_history
from tests.fakes import bind_session_factory, fail_project_json_write, use_project_manager
from tests.integration.server.derivative_sheet_support import solid_png_bytes

type EntryKind = Literal["http", "mcp"]


@pytest.fixture
async def parity_env(
    tmp_path: Path,
    file_db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[dict[str, Any]]:
    pm = ProjectManager(tmp_path / "data")
    use_project_manager(monkeypatch, pm)
    bind_session_factory(monkeypatch, file_db_factory)
    monkeypatch.setattr(assets_router, "async_session_factory", file_db_factory)

    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(assets_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)

    queue = GenerationQueue(project_manager=pm, session_factory=file_db_factory)
    services = Services(
        projects=pm,
        capabilities=Services.defaults(pm).capabilities,
        queue=queue,
        sessions=file_db_factory,
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield {"client": client, "pm": pm, "services": services}


def _seed_project(pm: ProjectManager, name: str) -> Path:
    pm.create_project(name)
    pm.create_project_metadata(name, name, "Anime", "narration")
    return pm.get_project_path(name)


async def _create_library_asset(
    client: httpx2.AsyncClient,
    *,
    asset_type: str,
    name: str,
    description: str = "",
    image_bytes: bytes | None = None,
) -> dict[str, Any]:
    files = {"image": (f"{name}.png", image_bytes, "image/png")} if image_bytes is not None else None
    resp = await client.post(
        "/api/v1/assets",
        data={"type": asset_type, "name": name, "description": description},
        files=files,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["asset"]


async def _apply_via(
    env: dict[str, Any],
    entry: EntryKind,
    *,
    target_project: str,
    asset_ids: list[str],
    conflict_policy: str = "skip",
) -> tuple[dict[str, Any] | None, str | None]:
    """返回 (normalized_payload, error_code)。"""
    if entry == "http":
        resp = await env["client"].post(
            "/api/v1/assets/apply-to-project",
            json={
                "asset_ids": asset_ids,
                "target_project": target_project,
                "conflict_policy": conflict_policy,
            },
        )
        if resp.status_code != 200:
            return None, f"http_{resp.status_code}"
        body = resp.json()
        # HTTP 在 resource_busy 上附带本地化 message，归一化去掉纯展示字段以对齐核心契约
        normalized = {
            "succeeded": body["succeeded"],
            "skipped": body["skipped"],
            "failed": [{"id": row["id"], "reason": row["reason"]} for row in body["failed"]],
        }
        return normalized, None

    pm: ProjectManager = env["pm"]
    outcome = await invoke_declaration(
        APPLY_GLOBAL_ASSETS,
        {"asset_ids": asset_ids, "conflict_policy": conflict_policy},
        ProjectScope(project_name=target_project, data_root=pm.data_root),
        CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
        env["services"],
    )
    if outcome.problem is not None:
        return None, outcome.problem.code
    assert outcome.value is not None
    return outcome.value, None


@pytest.mark.parametrize("entry", ["http", "mcp"])
async def test_version_registration_and_manifest_claims_parity(parity_env: dict[str, Any], entry: EntryKind) -> None:
    pm: ProjectManager = parity_env["pm"]
    src_dir = _seed_project(pm, "source")
    target_dir = _seed_project(pm, "target")

    # 在源项目准备角色主图、衍生图与参考音频，经 MCP 保存到全局库
    owner_bytes = solid_png_bytes((10, 120, 220))
    deriv_bytes = solid_png_bytes((220, 80, 10))
    audio_bytes = b"RIFF-parity-voice"
    pm.add_project_character("source", "林墨", "白衣剑客", "清冷")
    pm.install_asset_sheet_bytes("character", "source", "林墨", "characters/林墨.png", owner_bytes)
    deriv_rel = derivative_sheet_relative_path("character", "林墨", "战斗装")
    (src_dir / deriv_rel).parent.mkdir(parents=True, exist_ok=True)
    (src_dir / deriv_rel).write_bytes(deriv_bytes)
    audio_rel = "characters/refs_audio/林墨.wav"
    (src_dir / audio_rel).parent.mkdir(parents=True, exist_ok=True)
    (src_dir / audio_rel).write_bytes(audio_bytes)
    pm.update_asset_entry(
        "character",
        "source",
        "林墨",
        lambda entry_data: entry_data.update(
            {
                DERIVATIVES_FIELD: {"战斗装": {"description": "黑甲", "character_sheet": deriv_rel}},
                "reference_audio": audio_rel,
            }
        ),
    )

    saved = await invoke_declaration(
        SAVE_ASSET_TO_GLOBAL_LIBRARY,
        {"asset_type": "character", "name": "林墨"},
        ProjectScope(project_name="source", data_root=pm.data_root),
        CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
        parity_env["services"],
    )
    assert saved.problem is None
    assert saved.value is not None
    asset_id = saved.value["asset"]["id"]

    # 目标项目先有一版手动上传的林墨，验证覆盖保留历史并递增版本
    pm.add_character("target", "林墨", "旧版林墨")
    await asyncio.to_thread(
        install_manual_asset_sheet_upload,
        project_manager=pm,
        project_name="target",
        asset_type="character",
        name="林墨",
        sheet_path="characters/林墨.png",
        content=solid_png_bytes((1, 2, 3)),
        original_filename="old.png",
    )

    res, err = await _apply_via(
        parity_env, entry, target_project="target", asset_ids=[asset_id], conflict_policy="overwrite"
    )
    assert err is None
    assert res == {"succeeded": [{"id": asset_id, "name": "林墨"}], "skipped": [], "failed": []}

    vm = VersionManager(target_dir)
    owner_history = vm.get_versions("characters", "林墨")
    assert owner_history["current_version"] == 2
    assert [r["source"] for r in owner_history["versions"]] == [MANUAL_UPLOAD_VERSION_SOURCE] * 2
    deriv_history = vm.get_versions("character_derivatives", "林墨/战斗装")
    assert deriv_history["current_version"] == 1
    assert (target_dir / "characters/林墨.png").read_bytes() == owner_bytes
    assert (target_dir / deriv_rel).read_bytes() == deriv_bytes
    assert (target_dir / audio_rel).read_bytes() == audio_bytes

    resolver = ArtifactCurrencyResolver(target_dir)
    assert (
        resolver.compare(ArtifactKey.asset_sheet("character", "林墨"), artifact_path="characters/林墨.png").status
        is ArtifactStatus.CURRENT
    )
    assert (
        resolver.compare(derivative_artifact_key("character", "林墨", "战斗装"), artifact_path=deriv_rel).status
        is ArtifactStatus.CURRENT
    )


@pytest.mark.parametrize("entry", ["http", "mcp"])
@pytest.mark.parametrize("failure_point", ["project_json", "manifest_claim"])
async def test_failure_rollback_parity(
    parity_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    entry: EntryKind,
    failure_point: Literal["project_json", "manifest_claim"],
) -> None:
    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    target_dir = _seed_project(pm, "target")

    old_bytes = solid_png_bytes((5, 5, 5))
    pm.add_character("target", "Alice", "old alice")
    await asyncio.to_thread(
        install_manual_asset_sheet_upload,
        project_manager=pm,
        project_name="target",
        asset_type="character",
        name="Alice",
        sheet_path="characters/Alice.png",
        content=old_bytes,
        original_filename="alice.png",
    )

    alice = await _create_library_asset(
        client,
        asset_type="character",
        name="Alice",
        description="new alice",
        image_bytes=solid_png_bytes((200, 10, 10)),
    )
    bea = await _create_library_asset(
        client, asset_type="character", name="Bea", description="new bea", image_bytes=solid_png_bytes((10, 200, 10))
    )

    adapter = ProjectArtifactManifestAdapter(target_dir)
    before = {
        "project": pm.load_project("target"),
        "sheet": (target_dir / "characters/Alice.png").read_bytes(),
        "versions": read_version_history(target_dir),
        "claim": adapter.get_entry(ArtifactKey.asset_sheet("character", "Alice")),
    }

    if failure_point == "project_json":
        fail_project_json_write(monkeypatch, target_dir / "project.json")
    else:

        def _fail_claims(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("injected claim failure")

        monkeypatch.setattr(global_library, "register_artifact_entries_atomically", _fail_claims)

    res, err = await _apply_via(
        parity_env,
        entry,
        target_project="target",
        asset_ids=[alice["id"], bea["id"]],
        conflict_policy="overwrite",
    )
    assert res is None
    assert err == ("http_500" if entry == "http" else "internal_error")

    assert pm.load_project("target") == before["project"]
    assert (target_dir / "characters/Alice.png").read_bytes() == before["sheet"]
    assert not (target_dir / "characters/Bea.png").exists()
    assert read_version_history(target_dir) == before["versions"]
    assert adapter.get_entry(ArtifactKey.asset_sheet("character", "Alice")) == before["claim"]
    assert adapter.get_entry(ArtifactKey.asset_sheet("character", "Bea")) is None


async def test_apply_to_project_mcp_wire_contract_success_and_failure(parity_env: dict[str, Any]) -> None:
    """经由真实 Remote MCP Streamable HTTP 线协议验证 apply_global_assets 成功与失败编码。"""
    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    _seed_project(pm, "target")
    hero = await _create_library_asset(
        client,
        asset_type="character",
        name="WireHero",
        description="via wire",
        image_bytes=solid_png_bytes((30, 60, 90)),
    )

    async def verify_api_key(token: str) -> dict[str, str] | None:
        return {"sub": DEFAULT_USER_ID, "via": "apikey"} if token == "arc-valid" else None

    remote_server = build_remote_mcp_server(
        projects=pm,
        services=parity_env["services"],
        token_verifier=ArcApiKeyVerifier(verify_api_key),
    )
    mcp_app = FastAPI()
    mount_remote_mcp(mcp_app, remote_mcp_app(remote_server))

    async with (
        remote_server.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=mcp_app),
            base_url="http://localhost",
            headers={"Authorization": "Bearer arc-valid"},
            follow_redirects=True,
        ) as mcp_http,
        Client(streamable_http_client("http://localhost/mcp", http_client=mcp_http)) as session,
    ):
        ok_result = await session.call_tool(
            "apply_global_assets",
            {"project": "target", "asset_ids": [hero["id"]], "conflict_policy": "skip"},
        )
        missing_project_result = await session.call_tool(
            "apply_global_assets",
            {"project": "does_not_exist", "asset_ids": [hero["id"]], "conflict_policy": "skip"},
        )

    assert not ok_result.is_error
    assert ok_result.structured_content is not None
    payload = ok_result.structured_content["global_asset_apply"]
    assert payload == {
        "succeeded": [{"id": hero["id"], "name": "WireHero"}],
        "skipped": [],
        "failed": [],
    }
    assert (pm.get_project_path("target") / "characters/WireHero.png").is_file()

    assert missing_project_result.is_error
    assert missing_project_result.structured_content is not None
    assert missing_project_result.structured_content["problem"]["code"] in {"project_not_found", "invalid_project"}


@pytest.mark.parametrize("delete_timing", ["before_stage", "after_stage"])
async def test_concurrent_library_delete_does_not_abort_unrelated_asset_in_batch(
    parity_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    delete_timing: Literal["before_stage", "after_stage"],
) -> None:
    """并发删除批次中某条全局资产时，不得以 404 中断同批其他无关资产的应用。"""
    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    _seed_project(pm, "target")

    first = await _create_library_asset(
        client,
        asset_type="character",
        name="FirstChar",
        description="first",
        image_bytes=solid_png_bytes((200, 40, 40)),
    )
    second = await _create_library_asset(
        client,
        asset_type="character",
        name="SecondChar",
        description="second",
        image_bytes=solid_png_bytes((40, 200, 40)),
    )

    entered = asyncio.Event()
    release = asyncio.Event()
    if delete_timing == "before_stage":
        orig_lock = global_library.library_entry_lock

        @asynccontextmanager
        async def _pause_before_first(asset_id: str):
            if asset_id == first["id"] and not entered.is_set():
                entered.set()
                await release.wait()
            async with orig_lock(asset_id):
                yield

        monkeypatch.setattr(global_library, "library_entry_lock", _pause_before_first)
    else:
        # 源快照暂存完毕后、进入目标项目事务前删除第一条资产。
        orig_locks = global_library.asset_admission_locks

        @asynccontextmanager
        async def _pause_before_commit(project_name: str, *targets: Any):
            entered.set()
            await release.wait()
            async with orig_locks(project_name, *targets):
                yield

        monkeypatch.setattr(global_library, "asset_admission_locks", _pause_before_commit)

    async with asyncio.TaskGroup() as tasks:
        apply_task = tasks.create_task(
            client.post(
                "/api/v1/assets/apply-to-project",
                json={"asset_ids": [first["id"], second["id"]], "target_project": "target"},
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=10)
        del_resp = await client.delete(f"/api/v1/assets/{first['id']}")
        assert del_resp.status_code == 204
        assert not (pm.data_root / first["image_path"]).exists()
        release.set()

    apply_resp = apply_task.result()
    assert apply_resp.status_code == 200, apply_resp.text
    assert (pm.get_project_path("target") / "characters/SecondChar.png").is_file()
    if delete_timing == "before_stage":
        assert apply_resp.json() == {
            "succeeded": [{"id": second["id"], "name": "SecondChar"}],
            "skipped": [],
            "failed": [{"id": first["id"], "reason": "not_found"}],
        }
        return

    assert apply_resp.json() == {
        "succeeded": [
            {"id": first["id"], "name": "FirstChar"},
            {"id": second["id"], "name": "SecondChar"},
        ],
        "skipped": [],
        "failed": [],
    }
    assert (pm.get_project_path("target") / "characters/FirstChar.png").is_file()


async def test_replace_image_cleans_up_old_file_when_refresh_fails_after_commit(
    parity_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """换图已提交但随后的 refresh 失败时，旧本地图片文件仍须被清理。"""
    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    asset = await _create_library_asset(
        client,
        asset_type="character",
        name="RefreshFail",
        image_bytes=solid_png_bytes((10, 20, 30)),
    )
    old_file = pm.data_root / asset["image_path"]
    assert old_file.is_file()

    orig_refresh = AsyncSession.refresh
    injected = False

    async def _fail_once(self: AsyncSession, instance: Any, *args: Any, **kwargs: Any) -> None:
        nonlocal injected
        if not injected:
            injected = True
            raise RuntimeError("post-commit refresh failure")
        await orig_refresh(self, instance, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "refresh", _fail_once)
    replace_resp = await client.post(
        f"/api/v1/assets/{asset['id']}/image",
        files={"image": ("new.png", solid_png_bytes((200, 210, 220)), "image/png")},
    )
    assert replace_resp.status_code == 500
    assert not old_file.exists()

    get_resp = await client.get(f"/api/v1/assets/{asset['id']}")
    assert get_resp.status_code == 200
    new_path = get_resp.json()["asset"]["image_path"]
    assert new_path != asset["image_path"]
    assert (pm.data_root / new_path).is_file()


async def test_apply_isolates_remote_fetch_and_unreadable_source_failures(
    parity_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单条资产远端取回失败或源文件不可读时，仅该条报 image_missing，同批其余正常资产照常提交。"""
    from lib.material.work_files import MaterialFetchFailedError

    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    _seed_project(pm, "target")

    bad_fetch = await _create_library_asset(
        client,
        asset_type="character",
        name="RemoteFail",
        image_bytes=solid_png_bytes((220, 40, 40)),
    )
    unreadable = await _create_library_asset(
        client,
        asset_type="character",
        name="Unreadable",
        image_bytes=solid_png_bytes((40, 40, 220)),
    )
    good_asset = await _create_library_asset(
        client,
        asset_type="character",
        name="HealthyHero",
        image_bytes=solid_png_bytes((40, 220, 40)),
    )

    orig_ensure = global_library.ensure_global_image

    async def _fail_remote_for_one(data_root: Path, rel_path: str, *, session_factory: Any = None) -> Any:
        if rel_path == bad_fetch["image_path"]:
            raise MaterialFetchFailedError("s3_read_error")
        return await orig_ensure(data_root, rel_path, session_factory=session_factory)

    orig_open = Path.open
    unreadable_path = pm.data_root / unreadable["image_path"]
    read_attempted = False

    def _deny_source_read(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        nonlocal read_attempted
        if path == unreadable_path and mode == "rb":
            read_attempted = True
            raise PermissionError("source read denied")
        return orig_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _deny_source_read)
    monkeypatch.setattr(global_library, "ensure_global_image", _fail_remote_for_one)
    resp = await client.post(
        "/api/v1/assets/apply-to-project",
        json={"asset_ids": [bad_fetch["id"], unreadable["id"], good_asset["id"]], "target_project": "target"},
    )
    assert resp.status_code == 200, resp.text
    assert read_attempted
    assert resp.json() == {
        "succeeded": [{"id": good_asset["id"], "name": "HealthyHero"}],
        "skipped": [],
        "failed": [
            {"id": bad_fetch["id"], "reason": "image_missing"},
            {"id": unreadable["id"], "reason": "image_missing"},
        ],
    }
    assert (pm.get_project_path("target") / "characters/HealthyHero.png").is_file()
