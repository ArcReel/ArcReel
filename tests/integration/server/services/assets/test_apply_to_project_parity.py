"""全局资产库 apply_to_project HTTP 与 MCP 双入口一致性集成测试。

通过同一真实项目目录与真实 SQLite 数据库，成对验证 HTTP (`POST /api/v1/assets/apply-to-project`)
与 MCP (`APPLY_GLOBAL_ASSETS`) 在同名冲突、部分成功、版本登记与失败回滚四类核心契约上完全一致。
"""

import asyncio
from collections.abc import AsyncGenerator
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
from lib.project.asset_types import DERIVATIVES_FIELD, GLOBAL_LIBRARY_ASSET_TYPES
from lib.project.project_manager import ProjectManager
from server.agent_toolset.declaration import invoke_declaration
from server.agent_toolset.global_asset_library import (
    APPLY_GLOBAL_ASSETS,
    LIST_GLOBAL_ASSETS,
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
        workflow_planner=Services.defaults(pm).workflow_planner,
        capabilities=Services.defaults(pm).capabilities,
        queue=queue,
        sessions=file_db_factory,
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield {
            "client": client,
            "app": app,
            "pm": pm,
            "services": services,
            "queue": queue,
            "sessions": file_db_factory,
        }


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
async def test_name_conflicts_parity_across_policies_and_case_folding(
    parity_env: dict[str, Any], entry: EntryKind
) -> None:
    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    _seed_project(pm, "target")
    pm.add_project_scene("target", "Harbor", "project scene")
    pm.add_project_character("target", "Shared", "project character", "")

    same_name = await _create_library_asset(client, asset_type="scene", name="Harbor", description="lib harbor")
    case_only = await _create_library_asset(client, asset_type="scene", name="harbor", description="lib lower")
    cross_type = await _create_library_asset(client, asset_type="scene", name="Shared", description="lib shared")

    # skip：同名与仅大小写差异均跳过
    skipped_res, err = await _apply_via(
        parity_env, entry, target_project="target", asset_ids=[same_name["id"], case_only["id"]], conflict_policy="skip"
    )
    assert err is None
    assert skipped_res == {
        "succeeded": [],
        "skipped": [
            {"id": same_name["id"], "name": "Harbor"},
            {"id": case_only["id"], "name": "harbor"},
        ],
        "failed": [],
    }
    assert pm.load_project("target")["scenes"]["Harbor"]["description"] == "project scene"

    # overwrite：同类型精确匹配覆盖成功，跨类型与大小写差异均记 project_name_conflict
    overwrite_res, err = await _apply_via(
        parity_env,
        entry,
        target_project="target",
        asset_ids=[same_name["id"], case_only["id"], cross_type["id"]],
        conflict_policy="overwrite",
    )
    assert err is None
    assert overwrite_res == {
        "succeeded": [{"id": same_name["id"], "name": "Harbor"}],
        "skipped": [],
        "failed": [
            {"id": case_only["id"], "reason": "project_name_conflict"},
            {"id": cross_type["id"], "reason": "project_name_conflict"},
        ],
    }
    assert pm.load_project("target")["scenes"]["Harbor"]["description"] == "lib harbor"

    # rename：按全局名称占用递增后缀，跳过跨类型已有占用
    rename_res, err = await _apply_via(
        parity_env,
        entry,
        target_project="target",
        asset_ids=[case_only["id"], cross_type["id"]],
        conflict_policy="rename",
    )
    assert err is None
    assert rename_res == {
        "succeeded": [
            {"id": case_only["id"], "name": "harbor (2)"},
            {"id": cross_type["id"], "name": "Shared (2)"},
        ],
        "skipped": [],
        "failed": [],
    }
    assert set(pm.load_project("target")["scenes"]) == {"Harbor", "harbor (2)", "Shared (2)"}


@pytest.mark.parametrize("entry", ["http", "mcp"])
async def test_partial_success_parity_with_missing_and_busy_items(parity_env: dict[str, Any], entry: EntryKind) -> None:
    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    queue: GenerationQueue = parity_env["queue"]
    _seed_project(pm, "target")
    pm.add_project_character("target", "BusyHero", "original busy", "")

    valid = await _create_library_asset(
        client,
        asset_type="character",
        name="FreshHero",
        description="new hero",
        image_bytes=solid_png_bytes((20, 40, 60)),
    )
    busy = await _create_library_asset(
        client,
        asset_type="character",
        name="BusyHero",
        description="lib busy",
        image_bytes=solid_png_bytes((90, 20, 20)),
    )
    broken = await _create_library_asset(
        client, asset_type="scene", name="MissingImg", description="gone", image_bytes=solid_png_bytes((10, 10, 10))
    )
    (pm.data_root / broken["image_path"]).unlink()

    await queue.enqueue_task(
        project_name="target",
        task_type="character",
        media_type="image",
        resource_id="BusyHero",
        provider_id="test",
    )

    missing_id = "00000000-0000-0000-0000-000000000000"
    res, err = await _apply_via(
        parity_env,
        entry,
        target_project="target",
        asset_ids=[valid["id"], busy["id"], broken["id"], missing_id],
        conflict_policy="overwrite",
    )
    assert err is None
    assert res == {
        "succeeded": [{"id": valid["id"], "name": "FreshHero"}],
        "skipped": [],
        "failed": [
            {"id": broken["id"], "reason": "image_missing"},
            {"id": missing_id, "reason": "not_found"},
            {"id": busy["id"], "reason": "resource_busy"},
        ],
    }
    target = pm.load_project("target")
    assert target["characters"]["FreshHero"]["description"] == "new hero"
    assert target["characters"]["BusyHero"]["description"] == "original busy"
    assert "MissingImg" not in target["scenes"]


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
    deriv_rel = derivative_sheet_relative_path("林墨", "战斗装")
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
        resolver.compare(derivative_artifact_key("林墨", "战斗装"), artifact_path=deriv_rel).status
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

    if delete_timing == "before_stage":
        entered = asyncio.Event()
        release = asyncio.Event()
        orig_lock = global_library.library_entry_lock

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _pause_before_first(asset_id: str):
            if asset_id == first["id"] and not entered.is_set():
                entered.set()
                await release.wait()
            async with orig_lock(asset_id):
                yield

        monkeypatch.setattr(global_library, "library_entry_lock", _pause_before_first)
        apply_task = asyncio.create_task(
            client.post(
                "/api/v1/assets/apply-to-project",
                json={"asset_ids": [first["id"], second["id"]], "target_project": "target"},
            )
        )
        await entered.wait()
        del_resp = await client.delete(f"/api/v1/assets/{first['id']}")
        assert del_resp.status_code == 204
        release.set()
        apply_resp = await apply_task
        assert apply_resp.status_code == 200, apply_resp.text
        assert apply_resp.json() == {
            "succeeded": [{"id": second["id"], "name": "SecondChar"}],
            "skipped": [],
            "failed": [{"id": first["id"], "reason": "not_found"}],
        }
        assert (pm.get_project_path("target") / "characters/SecondChar.png").is_file()
        return

    # after_stage：在所有源快照暂存完毕后、进入目标项目事务前删除第一条资产，快照已冻结不受影响
    entered = asyncio.Event()
    release = asyncio.Event()
    orig_locks = global_library.asset_admission_locks

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _pause_before_commit(project_name: str, *targets: Any):
        entered.set()
        await release.wait()
        async with orig_locks(project_name, *targets):
            yield

    monkeypatch.setattr(global_library, "asset_admission_locks", _pause_before_commit)
    apply_task = asyncio.create_task(
        client.post(
            "/api/v1/assets/apply-to-project",
            json={"asset_ids": [first["id"], second["id"]], "target_project": "target"},
        )
    )
    await entered.wait()
    del_resp = await client.delete(f"/api/v1/assets/{first['id']}")
    assert del_resp.status_code == 204
    assert not (pm.data_root / first["image_path"]).exists()
    release.set()
    apply_resp = await apply_task
    assert apply_resp.status_code == 200, apply_resp.text
    assert apply_resp.json() == {
        "succeeded": [
            {"id": first["id"], "name": "FirstChar"},
            {"id": second["id"], "name": "SecondChar"},
        ],
        "skipped": [],
        "failed": [],
    }
    assert (pm.get_project_path("target") / "characters/FirstChar.png").is_file()
    assert (pm.get_project_path("target") / "characters/SecondChar.png").is_file()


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


async def test_http_list_empty_type_and_from_project_empty_override_name(parity_env: dict[str, Any]) -> None:
    """GET /assets?type= 视为省略筛选；POST /assets/from-project 空 override_name 回退原资源名。"""
    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    _seed_project(pm, "src")
    pm.add_character("src", "Hero", "brave")

    await _create_library_asset(client, asset_type="character", name="LibChar")
    await _create_library_asset(client, asset_type="scene", name="LibScene")

    list_resp = await client.get("/api/v1/assets", params={"type": ""})
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 2
    assert len(list_resp.json()["items"]) == 2

    save_resp = await client.post(
        "/api/v1/assets/from-project",
        json={
            "project_name": "src",
            "resource_type": "character",
            "resource_id": "Hero",
            "override_name": "",
        },
    )
    assert save_resp.status_code == 200, save_resp.text
    assert save_resp.json()["asset"]["name"] == "Hero"


def test_global_library_mcp_schema_matches_supported_asset_types() -> None:
    """MCP list/save 工具公开的 asset_type 枚举必须严格对齐 GLOBAL_LIBRARY_ASSET_TYPES（不含 product）。"""
    for decl in (LIST_GLOBAL_ASSETS, SAVE_ASSET_TO_GLOBAL_LIBRARY):
        schema = decl.input_schema
        prop = schema["properties"]["asset_type"]
        enum_values = set(prop["enum"])
        assert enum_values == GLOBAL_LIBRARY_ASSET_TYPES
        assert "product" not in enum_values


async def test_library_entry_lock_evicts_unused_entries_after_missing_apply(parity_env: dict[str, Any]) -> None:
    """应用已删除/不存在资产后，条目锁注册表不保留无使用者的过期锁。"""
    import lib.material.global_library as mat_global_lib

    pm: ProjectManager = parity_env["pm"]
    client: httpx2.AsyncClient = parity_env["client"]
    _seed_project(pm, "target")
    stale_id = "deleted-stale-asset-id"

    resp = await client.post(
        "/api/v1/assets/apply-to-project",
        json={"asset_ids": [stale_id], "target_project": "target"},
    )
    assert resp.status_code == 200
    assert resp.json()["failed"] == [{"id": stale_id, "reason": "not_found"}]
    loop_id = id(asyncio.get_running_loop())
    assert (loop_id, stale_id) not in mat_global_lib._ENTRY_LOCKS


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

    monkeypatch.setattr(global_library, "ensure_global_image", _fail_remote_for_one)
    resp = await client.post(
        "/api/v1/assets/apply-to-project",
        json={"asset_ids": [bad_fetch["id"], good_asset["id"]], "target_project": "target"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "succeeded": [{"id": good_asset["id"], "name": "HealthyHero"}],
        "skipped": [],
        "failed": [{"id": bad_fetch["id"], "reason": "image_missing"}],
    }
    assert (pm.get_project_path("target") / "characters/HealthyHero.png").is_file()


async def test_apply_mcp_sanitizes_unexpected_os_error(
    parity_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP apply_global_assets 遇到意外 OSError 时不得泄露宿主机路径。"""
    import tempfile as tempfile_mod

    pm: ProjectManager = parity_env["pm"]
    _seed_project(pm, "target")
    secret_path = "/Users/host-secret/private-root/stage"

    def _boom(*_args: Any, **_kwargs: Any) -> str:
        raise OSError(f"Permission denied: {secret_path}")

    monkeypatch.setattr(tempfile_mod, "mkdtemp", _boom)
    outcome = await invoke_declaration(
        APPLY_GLOBAL_ASSETS,
        {"asset_ids": ["any-id"], "conflict_policy": "skip"},
        ProjectScope(project_name="target", data_root=pm.data_root),
        CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
        parity_env["services"],
    )
    assert outcome.problem is not None
    assert outcome.problem.code == "internal_error"
    assert secret_path not in outcome.problem.detail
    assert "Permission denied" not in outcome.problem.detail
