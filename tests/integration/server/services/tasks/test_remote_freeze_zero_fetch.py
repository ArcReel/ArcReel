"""执行冻结与本地字节物化解耦的高层集成验收测试（Issue #4237）。

通过真实任务执行入口（``execute_image_edit_task``、``execute_video_task``、
``execute_reference_video_task``、``execute_resume_video_task``）、真实配置解析、
真实 SQLite 队列/数据库与对象存储/回收站路由验证全链路行为，仅替换外部 S3 SDK 与供应商网络边界。
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lib.artifacts.version_manager import VersionManager
from lib.asset_library.bindings import account_identity, confirm_binding, list_bindable_credentials
from lib.backends.http_status_errors import AmbiguousSubmitError
from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.models.asset_library import AssetLibraryAccount, ProviderAssetLink
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.object_storage import FormalObjectRef
from lib.db.repositories.builtin_provider_model_repo import BuiltinProviderModelRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.generation.generation_queue import GenerationQueue
from lib.material.formal_objects import (
    FREEZE_REF_PREFIX,
    REF_ACTIVE,
    TASK_HOLDER_PREFIX,
    holding_object_count,
    recover_formal_commits,
    retain_formal_objects,
    sweep_formal_objects,
)
from lib.material.project_media import get_unversioned_media_locator
from lib.project.project_manager import ProjectManager
from lib.script.reference_video.execution_checkpoint import (
    ProviderMediaInput,
    ReferenceSubmissionCheckpoint,
    StoryboardSubmissionCheckpoint,
    cleanup_staged_provider_media_async,
    stage_provider_media_for_task,
)
from lib.script.reference_video.request_projection import ReferenceProjectionBlockedError
from server.auth import CurrentUserInfo, get_current_user
from server.error_handlers import register_error_handlers
from server.routers import (
    characters,
    end_frames,
    file_view,
    files,
    object_storage,
    project_trash,
    projects,
    scenes,
    shot_uploads,
    versions,
)
from server.services.tasks import generation_tasks, image_edit_tasks, reference_video_tasks, resume_executor
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import (
    MP4_BYTES,
    bind_session_factory,
    bounded_poll_clock,
    captured_ark_clients,
    s3_client_error,
    use_generation_queue,
    use_object_storage_sdk,
    use_project_manager,
    use_video_thumbnail_extractor,
)
from tests.http_capture import capture_http, only_request, request_json
from tests.integration.server.derivative_sheet_support import (
    GENERATION_URL as DASHSCOPE_IMAGE_URL,
)
from tests.integration.server.derivative_sheet_support import (
    RESULT_URL as DASHSCOPE_RESULT_URL,
)
from tests.integration.server.derivative_sheet_support import (
    close_to,
    decode_data_url_image,
)

BUCKET = "freeze-zero-fetch-bucket"
S3_CONN = {
    "kind": "s3",
    "region": "cn-beijing",
    "endpoint": "https://tos-s3-cn-beijing.volces.com",
    "bucket": BUCKET,
    "addressing_style": "virtual",
    "access_key_id": "TEST-FREEZE-AK-0001",
    "secret_access_key": "TEST-FREEZE-SK-0001",
}
ALICE_RGB = (210, 45, 70)
TAVERN_RGB = (40, 165, 95)
START_RGB = (30, 95, 220)
END_RGB = (225, 165, 35)
EDITED_RGB = (150, 50, 210)


class _RecordingS3:
    """内存 S3 SDK 替身，记录每次 get/put/head/delete/presign 调用。"""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.issued_urls: dict[str, str] = {}

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        self.calls.append(("head_bucket", Bucket, ""))
        return {}

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        ContentType: str | None = None,
    ) -> dict[str, Any]:
        del ContentType
        self.calls.append(("put", Bucket, Key))
        self.objects[(Bucket, Key)] = Body
        return {"ETag": '"etag"'}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append(("head", Bucket, Key))
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {"ContentLength": len(self.objects[(Bucket, Key)]), "ETag": '"etag"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append(("get", Bucket, Key))
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append(("delete", Bucket, Key))
        self.objects.pop((Bucket, Key), None)
        return {}

    def generate_presigned_url(
        self,
        _client_method: str,
        *,
        Params: dict[str, Any],
        ExpiresIn: int,
    ) -> str:
        bucket, key = Params["Bucket"], Params["Key"]
        self.calls.append(("presign", bucket, key))
        url = f"https://{bucket}.s3.example/{key}?X-Amz-Expires={ExpiresIn}&X-Amz-Signature=sig"
        self.issued_urls[key] = url
        return url

    def op_keys(self, op: str, *, since: int = 0) -> list[str]:
        return [key for call_op, _bucket, key in self.calls[since:] if call_op == op]


def _png_bytes(rgb: tuple[int, int, int], size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    return buf.getvalue()


@dataclass
class _Harness:
    api: TestClient
    pm: ProjectManager
    s3: _RecordingS3
    sessions: async_sessionmaker[AsyncSession]
    queue: GenerationQueue
    project_dir: Path

    def evict_cache(self) -> int:
        resp = self.api.post("/api/v1/object-storage/work-cache/cleanup", json={})
        assert resp.status_code == 200, resp.text
        return int(resp.json()["removed"])

    async def enqueue_running_video_task(
        self,
        *,
        task_type: str,
        resource_id: str,
        provider_id: str,
        script_file: str = "episode_1.json",
    ) -> str:
        created = await self.queue.enqueue_task(
            project_name="demo",
            task_type=task_type,
            media_type="video",
            resource_id=resource_id,
            script_file=script_file,
            payload={"script_file": script_file},
            provider_id=provider_id,
        )
        task_id = str(created["task_id"])
        claimed = await self.queue.claim_next_task("video")
        assert claimed is not None
        assert claimed["task_id"] == task_id
        return task_id

    async def active_freeze_refs(self) -> list[FormalObjectRef]:
        async with self.sessions() as session:
            rows = (
                await session.execute(
                    select(FormalObjectRef).where(
                        FormalObjectRef.state == REF_ACTIVE,
                        FormalObjectRef.project_name.startswith(TASK_HOLDER_PREFIX),
                        FormalObjectRef.content_version_id.startswith(FREEZE_REF_PREFIX),
                    )
                )
            ).scalars()
            return list(rows)


async def _noop_thumbnail(*_args: Any, **_kwargs: Any) -> None:
    return None


@pytest.fixture
def remote_freeze_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_engine: AsyncEngine,
) -> Generator[_Harness]:
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.add_character("demo", "Alice", "Heroine")
    pm.add_project_scene("demo", "Tavern", "Warm wooden tavern")
    pm.save_script(
        "demo",
        {
            "episode": 1,
            "title": "Episode 1",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "novel_text": "opening scene",
                    "duration_seconds": 5,
                    "image_prompt": "neon alley",
                    "video_prompt": "slow push",
                    "characters_in_segment": ["Alice"],
                    "scenes": ["Tavern"],
                    "props": [],
                    "generated_assets": {},
                }
            ],
        },
        "episode_1.json",
    )

    s3 = _RecordingS3()
    queue = GenerationQueue(session_factory=sessions)

    with monkeypatch.context() as patch:
        use_project_manager(patch, pm)
        bind_session_factory(patch, sessions, engine=db_engine)
        use_object_storage_sdk(patch, lambda _cfg: s3)
        use_generation_queue(patch, queue)
        use_video_thumbnail_extractor(patch, _noop_thumbnail)

        app = FastAPI()

        async def _session():
            async with sessions() as session:
                yield session

        app.dependency_overrides[get_async_session] = _session
        app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester", role="admin")
        for router in (
            characters.router,
            scenes.router,
            end_frames.router,
            file_view.router,
            files.router,
            object_storage.router,
            project_trash.router,
            projects.router,
            shot_uploads.router,
            versions.router,
        ):
            app.include_router(router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        app.include_router(files.public_router, prefix="/api/v1")
        register_error_handlers(app)

        with TestClient(app) as client:
            assert client.put("/api/v1/object-storage/connection", json=S3_CONN).is_success
            assert client.put("/api/v1/object-storage/new-image-target", json={"target": "object_storage"}).is_success
            yield _Harness(
                api=client,
                pm=pm,
                s3=s3,
                sessions=sessions,
                queue=queue,
                project_dir=pm.get_project_path("demo"),
            )


def _latest_version_record(env: _Harness, resource_type: str, resource_id: str) -> dict[str, Any]:
    manager = VersionManager(env.project_dir)
    history = manager.resource_records([(resource_type, resource_id)])[resource_type][resource_id]
    return history["versions"][-1]


def _upload_remote_character(env: _Harness, name: str, data: bytes) -> dict[str, Any]:
    resp = env.api.post(
        f"/api/v1/projects/demo/upload/character?name={name}",
        files={"file": (f"{name}.png", data, "image/png")},
    )
    assert resp.status_code == 200, resp.text
    return _latest_version_record(env, "characters", name)


def _upload_remote_scene(env: _Harness, name: str, data: bytes) -> dict[str, Any]:
    resp = env.api.post(
        f"/api/v1/projects/demo/upload/scene?name={name}",
        files={"file": (f"{name}.png", data, "image/png")},
    )
    assert resp.status_code == 200, resp.text
    return _latest_version_record(env, "scenes", name)


def _seed_reference_video_project(env: _Harness) -> None:
    """将 demo 项目切换为参考生视频模式并写入含 Alice 与 Tavern 的单元剧本。"""

    def _enable_r2v(project: dict[str, Any]) -> None:
        project["generation_mode"] = "reference_video"
        project["aspect_ratio"] = "16:9"
        project["narration_delivery"] = "none"

    env.pm.update_project("demo", _enable_r2v)
    env.pm.save_script(
        "demo",
        {
            "episode": 1,
            "title": "Episode 1",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "video_units": [
                {
                    "unit_id": "E1U1",
                    "text": "@Alice walks into @Tavern.",
                    "duration_seconds": 5,
                    "note": None,
                    "generated_assets": {
                        "storyboard_image": None,
                        "storyboard_last_image": None,
                        "grid_id": None,
                        "grid_cell_index": None,
                        "video_clip": None,
                        "video_uri": None,
                        "status": "pending",
                    },
                }
            ],
        },
        "episode_1.json",
        validate=False,
    )


async def _configure_ark_with_asset_library(
    env: _Harness,
    *,
    image_input_mode: str,
    alice_record: dict[str, Any],
    alice_link_state: str = "active",
    alice_asset_id: str | None = "asset-alice-ready-1",
) -> None:
    """配置真实 Ark Seedance 2.0 推理凭证与已确认的素材库绑定，并为 Alice 写入 ProviderAssetLink。"""
    async with env.sessions.begin() as session:
        config = ConfigService(session)
        await CredentialRepository(session).create(provider="ark", name="default", api_key="TEST-ARK-KEY-0001")
        await config.set_provider_config("ark", "api_key", "TEST-ARK-KEY-0001")
        await config.set_setting("default_video_backend", "ark/doubao-seedance-2-0-260128")
        await BuiltinProviderModelRepository(session).set_image_input_mode(
            "ark", "doubao-seedance-2-0-260128", image_input_mode
        )

    async with env.sessions.begin() as session:
        account = AssetLibraryAccount(
            site="cn",
            name="ark-assets",
            region="cn-beijing",
            project_name="default",
            access_key_id="TEST-VOLC-AK-0001",
            secret_access_key="TEST-VOLC-SK-0001",
        )
        session.add(account)
        await session.flush()

        creds = await list_bindable_credentials(session)
        ark_cred = next(c for c in creds if c.credential_type == "builtin" and c.provider == "ark")
        await confirm_binding(session, account, ark_cred)

        session.add(
            ProviderAssetLink(
                account_id=account.id,
                account_identity=account_identity(account.site, account.access_key_id),
                project_name="demo",
                content_version_id=alice_record["content_version_id"],
                content_digest=alice_record["content_digest"],
                resource_type="characters",
                resource_id="Alice",
                version=alice_record["version"],
                locator_path="characters/Alice.png",
                origin="uploaded",
                site=account.site,
                region=account.region,
                provider_project_name=account.project_name,
                state=alice_link_state,
                provider_asset_id=alice_asset_id if alice_link_state == "active" else None,
                error_code="invalid_image" if alice_link_state == "failed" else None,
                error_message="provider rejected image" if alice_link_state == "failed" else None,
                submit_name="submit-alice-1",
                selected=True,
            )
        )


async def test_image_edit_evicted_remote_url_endpoint_is_zero_get_zero_put(remote_freeze_env: _Harness) -> None:
    """AC #1：高层图片编辑入口消费缓存已淘汰的远端正式对象，URL 传图全程输入侧 GET=0、中转 PUT=0。"""
    env = remote_freeze_env
    alice_bytes = _png_bytes(ALICE_RGB)
    alice_record = _upload_remote_character(env, "Alice", alice_bytes)
    alice_key = alice_record["storage"]["key"]
    assert env.evict_cache() >= 1
    assert not (env.project_dir / "characters" / "Alice.png").exists()

    async with env.sessions.begin() as session:
        config = ConfigService(session)
        await config.set_provider_config("dashscope", "api_key", "TEST-DASHSCOPE-KEY")
        await config.set_setting("default_image_backend", "dashscope/qwen-image-2.0")
        await BuiltinProviderModelRepository(session).set_image_input_mode("dashscope", "qwen-image-2.0", "url")

    assert env.api.put("/api/v1/object-storage/new-image-target", json={"target": "local"}).is_success

    edited_bytes = _png_bytes(EDITED_RGB)
    mark = len(env.s3.calls)
    with capture_http() as router:
        submit = router.post(DASHSCOPE_IMAGE_URL).mock(
            return_value=httpx.Response(
                200, json={"output": {"choices": [{"message": {"content": [{"image": DASHSCOPE_RESULT_URL}]}}]}}
            )
        )
        router.get(DASHSCOPE_RESULT_URL).mock(return_value=httpx.Response(200, content=edited_bytes))
        outcome = await image_edit_tasks.execute_image_edit_task(
            "demo",
            "Alice",
            {"resource_type": "character", "prompt": "change jacket to blue"},
            task_id="edit-url-1",
        )

    assert outcome["version"] == 2
    assert env.s3.op_keys("get", since=mark) == []
    assert env.s3.op_keys("put", since=mark) == []
    assert env.s3.op_keys("presign", since=mark) == [alice_key]

    content = request_json(only_request(submit))["input"]["messages"][0]["content"]
    [sent_url] = [item["image"] for item in content if "image" in item]
    assert sent_url == env.s3.issued_urls[alice_key]
    assert (env.project_dir / "characters" / "Alice.png").read_bytes() != alice_bytes
    assert await env.active_freeze_refs() == []


async def test_storyboard_video_evicted_remote_start_and_end_frame_url_zero_fetch_and_v7_checkpoint(
    remote_freeze_env: _Harness,
) -> None:
    """AC #1 & #4：分镜视频任务（已淘汰远端首帧 + 无版本远端尾帧）经 URL 传图全程 GET=0、PUT=0，
    checkpoint v7 记录不可变远端定位且不创建 provider_media 副本目录。
    """
    env = remote_freeze_env
    start_bytes = _png_bytes(START_RGB)
    end_bytes = _png_bytes(END_RGB)
    sb_resp = env.api.post(
        "/api/v1/projects/demo/shots/E1S01/upload/storyboard?script_file=episode_1.json",
        files={"file": ("start.png", start_bytes, "image/png")},
    )
    assert sb_resp.status_code == 200, sb_resp.text
    ef_resp = env.api.post(
        "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
        files={"file": ("end.png", end_bytes, "image/png")},
    )
    assert ef_resp.status_code == 200, ef_resp.text

    start_record = _latest_version_record(env, "storyboards", "E1S01")
    start_key = start_record["storage"]["key"]
    end_locator = get_unversioned_media_locator(env.project_dir, "end_frames/scene_E1S01.png")
    assert end_locator is not None
    assert end_locator.stored is not None
    end_key = end_locator.stored.key

    assert env.evict_cache() >= 2
    assert not (env.project_dir / "storyboards" / "scene_E1S01.png").exists()
    assert not (env.project_dir / "end_frames" / "scene_E1S01.png").exists()

    async with env.sessions.begin() as session:
        config = ConfigService(session)
        await config.set_provider_config("kling", "access_key", "KLING-AK")
        await config.set_provider_config("kling", "secret_key", "KLING-SK-0123456789abcdef0123456789abcdef")
        await config.set_setting("default_video_backend", "kling/kling-v3")
        await BuiltinProviderModelRepository(session).set_image_input_mode("kling", "kling-v3", "url")

    task_id = await env.enqueue_running_video_task(task_type="video", resource_id="E1S01", provider_id="kling")

    mark = len(env.s3.calls)
    with capture_http() as router:
        submit = router.post("https://api-beijing.klingai.com/v1/videos/image2video").mock(
            return_value=httpx.Response(200, json={"code": 0, "data": {"task_id": "kling-job-1"}})
        )
        router.get("https://api-beijing.klingai.com/v1/videos/image2video/kling-job-1").mock(
            return_value=httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "task_status": "succeed",
                        "task_result": {"videos": [{"url": "https://cdn.kling.test/v1.mp4", "duration": "5"}]},
                    },
                },
            )
        )
        router.get("https://cdn.kling.test/v1.mp4").mock(return_value=httpx.Response(200, content=MP4_BYTES))

        outcome = await generation_tasks.execute_video_task(
            "demo",
            "E1S01",
            {"script_file": "episode_1.json", "resolution": "1080p"},
            task_id=task_id,
        )

    assert outcome["version"] == 1
    assert env.s3.op_keys("get", since=mark) == []
    assert env.s3.op_keys("put", since=mark) == []
    assert set(env.s3.op_keys("presign", since=mark)) == {start_key, end_key}

    body = request_json(only_request(submit))
    assert body["image"] == env.s3.issued_urls[start_key]
    assert body["image_tail"] == env.s3.issued_urls[end_key]

    row = await env.queue.get_task(task_id)
    assert row is not None
    assert row["execution_checkpoint_json"]
    checkpoint = StoryboardSubmissionCheckpoint.from_json(row["execution_checkpoint_json"])
    assert checkpoint.schema_version == 7
    assert len(checkpoint.media) == 2
    assert all(m.staged_locator is None and m.storage is not None for m in checkpoint.media)
    assert checkpoint.media[0].storage is not None
    assert checkpoint.media[0].storage.key == start_key
    assert checkpoint.media[1].storage is not None
    assert checkpoint.media[1].storage.key == end_key
    assert not (env.project_dir / ".arcreel" / "tasks" / task_id / "provider_media").exists()
    assert await env.active_freeze_refs() == []


async def test_reference_video_evicted_remote_asset_uri_url_and_mixed_inline_and_unusable_link(
    remote_freeze_env: _Harness,
) -> None:
    """AC #1 & #2：
    1. URL 模式下：已就绪 asset:// 槽位直接引用（不回源、不签 URL），普通远端槽位直签 URL（GET=0, PUT=0）。
    2. 混合输入（inline 模式下 asset:// + 远端内联槽位）：仅内联槽位按需回源（GET=1）且字节精确一致，
       asset:// 槽位不回源（GET=0）。
    3. 不可用（processing/failed）供应商素材关联在提交前原样报错，零回源、零提交。
    """
    env = remote_freeze_env
    alice_bytes = _png_bytes(ALICE_RGB)
    tavern_bytes = _png_bytes(TAVERN_RGB)
    alice_record = _upload_remote_character(env, "Alice", alice_bytes)
    tavern_record = _upload_remote_scene(env, "Tavern", tavern_bytes)
    alice_key = alice_record["storage"]["key"]
    tavern_key = tavern_record["storage"]["key"]
    _seed_reference_video_project(env)

    assert env.evict_cache() >= 2
    assert not (env.project_dir / "characters" / "Alice.png").exists()
    assert not (env.project_dir / "scenes" / "Tavern.png").exists()

    await _configure_ark_with_asset_library(env, image_input_mode="url", alice_record=alice_record)

    captured_url_kwargs: list[dict[str, Any]] = []
    ark_client = MagicMock()

    def _create_url(**kwargs: Any) -> Any:
        captured_url_kwargs.append(kwargs)
        return MagicMock(id="cgt-r2v-url-1")

    ark_client.content_generation.tasks.create = MagicMock(side_effect=_create_url)
    ark_client.content_generation.tasks.get = MagicMock(
        return_value=MagicMock(
            status="succeeded",
            content=MagicMock(video_url="https://ark-cdn.test/r2v-1.mp4"),
            duration=5,
            ratio="16:9",
            resolution="720p",
            seed=None,
            usage=MagicMock(completion_tokens=40),
            error=None,
        )
    )

    task_url = await env.enqueue_running_video_task(task_type="reference_video", resource_id="E1U1", provider_id="ark")

    mark = len(env.s3.calls)
    with captured_ark_clients("lib.backends.video_backends.ark", ark_client), capture_http() as router:
        router.get("https://ark-cdn.test/r2v-1.mp4").mock(return_value=httpx.Response(200, content=MP4_BYTES))
        await reference_video_tasks.execute_reference_video_task(
            "demo",
            "E1U1",
            {"script_file": "episode_1.json"},
            task_id=task_url,
        )

    assert env.s3.op_keys("get", since=mark) == []
    assert env.s3.op_keys("put", since=mark) == []
    assert env.s3.op_keys("presign", since=mark) == [tavern_key]
    assert alice_key not in env.s3.op_keys("presign", since=mark)

    sent_refs = [
        item["image_url"]["url"]
        for item in captured_url_kwargs[0]["content"]
        if item.get("type") == "image_url" and item.get("role") == "reference_image"
    ]
    assert sent_refs == ["asset://asset-alice-ready-1", env.s3.issued_urls[tavern_key]]

    row = await env.queue.get_task(task_url)
    assert row is not None
    assert row["execution_checkpoint_json"]
    checkpoint = ReferenceSubmissionCheckpoint.from_json(row["execution_checkpoint_json"])
    assert checkpoint.schema_version == 7
    assert all(m.staged_locator is None and m.storage is not None for m in checkpoint.media)
    assert len(checkpoint.provider_asset_references) == 1
    assert checkpoint.provider_asset_references[0].asset_uri == "asset://asset-alice-ready-1"
    assert await env.active_freeze_refs() == []
    await env.queue.mark_task_succeeded(task_url, {})

    async with env.sessions.begin() as session:
        await BuiltinProviderModelRepository(session).set_image_input_mode(
            "ark", "doubao-seedance-2-0-260128", "inline"
        )

    captured_inline_kwargs: list[dict[str, Any]] = []
    ark_inline_client = MagicMock()

    def _create_inline(**kwargs: Any) -> Any:
        captured_inline_kwargs.append(kwargs)
        return MagicMock(id="cgt-r2v-inline-1")

    ark_inline_client.content_generation.tasks.create = MagicMock(side_effect=_create_inline)
    ark_inline_client.content_generation.tasks.get = MagicMock(
        return_value=MagicMock(
            status="succeeded",
            content=MagicMock(video_url="https://ark-cdn.test/r2v-2.mp4"),
            duration=5,
            ratio="16:9",
            resolution="720p",
            seed=None,
            usage=MagicMock(completion_tokens=40),
            error=None,
        )
    )

    task_inline = await env.enqueue_running_video_task(
        task_type="reference_video", resource_id="E1U1", provider_id="ark"
    )

    mark_inline = len(env.s3.calls)
    with captured_ark_clients("lib.backends.video_backends.ark", ark_inline_client), capture_http() as router:
        router.get("https://ark-cdn.test/r2v-2.mp4").mock(return_value=httpx.Response(200, content=MP4_BYTES))
        await reference_video_tasks.execute_reference_video_task(
            "demo",
            "E1U1",
            {"script_file": "episode_1.json"},
            task_id=task_inline,
        )

    assert env.s3.op_keys("get", since=mark_inline) == [tavern_key]
    assert env.s3.op_keys("put", since=mark_inline) == []
    inline_refs = [
        item["image_url"]["url"]
        for item in captured_inline_kwargs[0]["content"]
        if item.get("type") == "image_url" and item.get("role") == "reference_image"
    ]
    assert inline_refs[0] == "asset://asset-alice-ready-1"
    assert inline_refs[1].startswith("data:image/")
    assert close_to(decode_data_url_image(inline_refs[1]).convert("RGB").getpixel((8, 8)), TAVERN_RGB)
    assert await env.active_freeze_refs() == []
    await env.queue.mark_task_succeeded(task_inline, {})

    async with env.sessions.begin() as session:
        link = (await session.execute(select(ProviderAssetLink))).scalar_one()
        link.state = "processing"
        link.provider_asset_id = None

    ark_blocked_client = MagicMock()
    ark_blocked_client.content_generation.tasks.create = MagicMock()
    task_blocked = await env.enqueue_running_video_task(
        task_type="reference_video", resource_id="E1U1", provider_id="ark"
    )

    mark_blocked = len(env.s3.calls)
    with (
        captured_ark_clients("lib.backends.video_backends.ark", ark_blocked_client),
        pytest.raises(ReferenceProjectionBlockedError) as exc_info,
    ):
        await reference_video_tasks.execute_reference_video_task(
            "demo",
            "E1U1",
            {"script_file": "episode_1.json"},
            task_id=task_blocked,
        )

    assert exc_info.value.problem.code == "provider_asset_link_processing"
    assert ark_blocked_client.content_generation.tasks.create.call_count == 0
    assert env.s3.op_keys("get", since=mark_blocked) == []
    assert env.s3.op_keys("put", since=mark_blocked) == []
    assert await env.active_freeze_refs() == []


async def test_post_freeze_replace_delete_crash_recovery_and_convergence_lifecycle(
    remote_freeze_env: _Harness,
) -> None:
    """AC #3：
    1. 执行冻结后原图被替换且旧版清入回收站/清空，短期冻结保护阻止回收，按需读取仍拿到精确冻结内容；
       保护释放后原已失引对象可被正常回收。
    2. 模拟进程崩溃遗留的 ``task:*`` + ``freeze:*`` 保护引用，由 ``recover_formal_commits`` 清理并回收失引对象。
    3. 冻结保护引用存在期间不阻塞对象存储向本地收敛（``holding_object_count`` 忽略 ``task:`` 持有方）。
    """
    env = remote_freeze_env
    original_bytes = _png_bytes(ALICE_RGB)
    replaced_bytes = _png_bytes(TAVERN_RGB)
    original_record = _upload_remote_character(env, "Alice", original_bytes)
    original_key = original_record["storage"]["key"]
    assert env.evict_cache() >= 1
    assert not (env.project_dir / "characters" / "Alice.png").exists()

    [staged] = await stage_provider_media_for_task(
        env.project_dir,
        "task-protect-1",
        (
            ProviderMediaInput(
                path=env.project_dir / "characters" / "Alice.png",
                role="reference_image",
                logical_type="character",
                logical_name="Alice",
                kind="sheet",
            ),
        ),
    )
    assert staged.staged_locator is None
    assert staged.storage is not None
    assert staged.storage.key == original_key
    assert len(await env.active_freeze_refs()) == 1

    async with env.sessions() as session:
        holding_with_freeze = await holding_object_count(session, staged.storage.connection_id)
    assert holding_with_freeze == 1

    _upload_remote_character(env, "Alice", replaced_bytes)
    del_resp = env.api.delete(f"/api/v1/projects/demo/file-view?path={original_record['file']}")
    assert del_resp.status_code == 200, del_resp.text
    assert env.api.delete("/api/v1/projects/demo/trash").status_code == 200
    assert env.evict_cache() >= 1
    await retain_formal_objects(env.pm.projects_dir, session_factory=env.sessions)
    await sweep_formal_objects(session_factory=env.sessions)
    assert (BUCKET, original_key) in env.s3.objects

    from lib.material.frozen_images import load_frozen_image_bytes

    loaded = await load_frozen_image_bytes(
        staged.to_frozen_image_descriptor(env.project_dir),
        session_factory=env.sessions,
    )
    assert hashlib.sha256(loaded).hexdigest() == original_record["content_digest"]
    assert loaded == original_bytes

    await cleanup_staged_provider_media_async(env.project_dir, "task-protect-1")
    assert await env.active_freeze_refs() == []
    await retain_formal_objects(env.pm.projects_dir, session_factory=env.sessions)
    await sweep_formal_objects(session_factory=env.sessions)
    assert (BUCKET, original_key) not in env.s3.objects

    ef_bytes = _png_bytes(END_RGB)
    ef_resp = env.api.post(
        "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
        files={"file": ("ef.png", ef_bytes, "image/png")},
    )
    assert ef_resp.status_code == 200, ef_resp.text
    ef_locator = get_unversioned_media_locator(env.project_dir, "end_frames/scene_E1S01.png")
    assert ef_locator is not None
    assert ef_locator.stored is not None
    ef_key = ef_locator.stored.key
    assert env.evict_cache() >= 1

    [ef_staged] = await stage_provider_media_for_task(
        env.project_dir,
        "task-crashed-1",
        (
            ProviderMediaInput(
                path=env.project_dir / "end_frames" / "scene_E1S01.png",
                role="end_image",
                logical_type="storyboard",
                logical_name="E1S01",
                kind="last_frame",
            ),
        ),
    )
    assert ef_staged.storage == ef_locator.stored

    clear_ef = env.api.delete("/api/v1/projects/demo/shots/E1S01/end-frame?script_file=episode_1.json")
    assert clear_ef.status_code == 200, clear_ef.text
    empty_trash = env.api.delete("/api/v1/projects/demo/trash")
    assert empty_trash.status_code == 200, empty_trash.text

    await retain_formal_objects(env.pm.projects_dir, session_factory=env.sessions)
    await sweep_formal_objects(session_factory=env.sessions)
    assert (BUCKET, ef_key) in env.s3.objects

    async with env.sessions() as session:
        assert (
            await session.execute(
                select(FormalObjectRef).where(
                    FormalObjectRef.project_name == f"{TASK_HOLDER_PREFIX}task-crashed-1",
                    FormalObjectRef.content_version_id.startswith(FREEZE_REF_PREFIX),
                )
            )
        ).scalar_one_or_none() is not None

    async with env.sessions.begin() as session:
        crashed_ref = (
            await session.execute(
                select(FormalObjectRef).where(
                    FormalObjectRef.project_name == f"{TASK_HOLDER_PREFIX}task-crashed-1",
                    FormalObjectRef.content_version_id.startswith(FREEZE_REF_PREFIX),
                )
            )
        ).scalar_one()
        session.add(
            FormalObjectRef(
                object_id=crashed_ref.object_id,
                project_name=f"{TASK_HOLDER_PREFIX}dead-proc-task",
                content_version_id=f"{FREEZE_REF_PREFIX}stale-after-crash",
                state=REF_ACTIVE,
            )
        )
    await cleanup_staged_provider_media_async(env.project_dir, "task-crashed-1")
    assert (BUCKET, ef_key) in env.s3.objects

    await recover_formal_commits(session_factory=env.sessions)
    await retain_formal_objects(env.pm.projects_dir, session_factory=env.sessions)
    await sweep_formal_objects(session_factory=env.sessions)
    assert (BUCKET, ef_key) not in env.s3.objects

    [staged_for_conv] = await stage_provider_media_for_task(
        env.project_dir,
        "task-conv-1",
        (
            ProviderMediaInput(
                path=env.project_dir / "characters" / "Alice.png",
                role="reference_image",
                logical_type="character",
                logical_name="Alice",
                kind="sheet",
            ),
        ),
    )
    assert staged_for_conv.storage is not None
    assert len(await env.active_freeze_refs()) == 1

    plan_resp = env.api.get("/api/v1/object-storage/connection/relocation-plan")
    assert plan_resp.status_code == 200, plan_resp.text
    plan = plan_resp.json()
    conv_resp = env.api.post(
        "/api/v1/object-storage/connection/relocation/run",
        json={
            "mode": "delete",
            "expected_connection_id": plan["connection_id"],
            "delete_remote_objects": True,
        },
    )
    assert conv_resp.status_code == 200, conv_resp.text
    assert conv_resp.json()["status"] == "completed"
    assert conv_resp.json()["new_image_target"] == "local"
    assert (env.project_dir / "characters" / "Alice.png").read_bytes() == replaced_bytes
    assert await env.active_freeze_refs() == []


async def test_v7_remote_checkpoint_resume_polls_without_resubmit_and_ambiguous_submit_retains_lease(
    remote_freeze_env: _Harness,
) -> None:
    """AC #4：
    1. 持久化 v7 远端描述符检查点与 provider_job_id 后，续跑只轮询和取件、不重复付费提交、不回源输入图，
       并保留同一冻结身份元数据。
    2. 提交结果未知（网络超时）时保留外部取图租约（ambiguous），不提前释放。
    """
    env = remote_freeze_env
    start_bytes = _png_bytes(START_RGB)
    sb_resp = env.api.post(
        "/api/v1/projects/demo/shots/E1S01/upload/storyboard?script_file=episode_1.json",
        files={"file": ("start.png", start_bytes, "image/png")},
    )
    assert sb_resp.status_code == 200, sb_resp.text
    start_record = _latest_version_record(env, "storyboards", "E1S01")
    start_key = start_record["storage"]["key"]
    assert env.evict_cache() >= 1

    async with env.sessions.begin() as session:
        config = ConfigService(session)
        await config.set_provider_config("kling", "access_key", "KLING-AK")
        await config.set_provider_config("kling", "secret_key", "KLING-SK-0123456789abcdef0123456789abcdef")
        await config.set_setting("default_video_backend", "kling/kling-v2-6")
        await BuiltinProviderModelRepository(session).set_image_input_mode("kling", "kling-v2-6", "url")

    task_id = await env.enqueue_running_video_task(task_type="video", resource_id="E1S01", provider_id="kling")

    with capture_http() as router, bounded_poll_clock():
        router.post("https://api-beijing.klingai.com/v1/videos/image2video").mock(
            return_value=httpx.Response(200, json={"code": 0, "data": {"task_id": "kling-resume-job-1"}})
        )
        router.get("https://api-beijing.klingai.com/v1/videos/image2video/kling-resume-job-1").mock(
            side_effect=httpx.ConnectError("simulated crash during poll")
        )
        with pytest.raises(RuntimeError, match="simulated crash during poll"):
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
                task_id=task_id,
            )

    task_row = await env.queue.get_task(task_id)
    assert task_row is not None
    persisted_job_id = task_row["provider_job_id"]
    assert isinstance(persisted_job_id, str)
    assert "kling-resume-job-1" in persisted_job_id
    assert task_row["execution_checkpoint_json"] is not None
    saved_cp = StoryboardSubmissionCheckpoint.from_json(task_row["execution_checkpoint_json"])
    assert saved_cp.schema_version == 7
    assert saved_cp.media[0].staged_locator is None
    assert saved_cp.media[0].storage is not None
    assert saved_cp.media[0].storage.key == start_key

    mark_resume = len(env.s3.calls)
    with capture_http() as router:
        resubmit = router.post("https://api-beijing.klingai.com/v1/videos/image2video").mock(
            return_value=httpx.Response(500, json={"message": "must not resubmit"})
        )
        poll = router.get("https://api-beijing.klingai.com/v1/videos/image2video/kling-resume-job-1").mock(
            return_value=httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "task_status": "succeed",
                        "task_result": {"videos": [{"url": "https://cdn.kling.test/resumed.mp4", "duration": "5"}]},
                    },
                },
            )
        )
        router.get("https://cdn.kling.test/resumed.mp4").mock(return_value=httpx.Response(200, content=MP4_BYTES))

        resumed = await resume_executor.execute_resume_video_task(task_row, job_id=persisted_job_id)

    assert resumed["version"] == 1
    assert resubmit.call_count == 0
    assert poll.call_count == 1
    assert env.s3.op_keys("get", since=mark_resume) == []
    assert env.s3.op_keys("put", since=mark_resume) == []
    assert await env.active_freeze_refs() == []

    v1_record = _latest_version_record(env, "videos", "E1S01")
    assert v1_record["execution_checkpoint_schema_version"] == 7
    assert v1_record["execution_request_digest"] == saved_cp.request_digest
    assert v1_record["execution_provider_media"][0]["storage"]["key"] == start_key
    assert v1_record["execution_provider_media"][0]["staged_locator"] is None
    await env.queue.mark_task_succeeded(task_id, resumed)

    ambiguous_task_id = await env.enqueue_running_video_task(
        task_type="video", resource_id="E1S01", provider_id="kling"
    )

    with capture_http() as router:
        router.post("https://api-beijing.klingai.com/v1/videos/image2video").mock(
            side_effect=httpx.ReadTimeout("ambiguous timeout after submit")
        )
        with pytest.raises(AmbiguousSubmitError):
            await generation_tasks.execute_video_task(
                "demo",
                "E1S01",
                {"script_file": "episode_1.json"},
                task_id=ambiguous_task_id,
            )

    async with env.sessions() as session:
        leases = list(
            (
                await session.execute(
                    select(ExternalImageLease).where(ExternalImageLease.holder_id == ambiguous_task_id)
                )
            ).scalars()
        )
    assert len(leases) == 1
    assert leases[0].state == "active"
    assert leases[0].outcome == "ambiguous"
    assert await env.active_freeze_refs() == []
