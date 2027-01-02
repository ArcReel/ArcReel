"""角色衍生资产图的生成任务：出站请求形态、准入拒绝、产物坐标与过期判定。

判据落在真实发出去的那次请求上（capture_http() 在 transport 层拦截），断言它是**以本体资产图为
输入**的图像编辑请求，且守卫与反向约束经过资产图模版渲染。
"""

import httpx2
import pytest

from lib.backends.image_backends.dashscope import DashScopeImageBackend
from lib.generation.generation_queue import DispatchProviderChanged
from lib.project.asset_derivatives import derivative_sheet_relative_path
from server.services.tasks.derivative_sheet_tasks import execute_derivative_sheet_task
from server.services.tasks.generation_tasks import execute_generation_task
from server.services.tasks.image_edit_tasks import execute_image_edit_task
from tests.fakes import use_project_manager
from tests.http_capture import capture_http, only_request, request_json
from tests.integration.server.derivative_sheet_support import (
    GENERATION_URL,
    OWNER_LEFT_RGB,
    OWNER_RIGHT_RGB,
    OWNER_SHEET_SIZE,
    RESULT_IMAGE_RGB,
    RESULT_URL,
    build_generator,
    close_to,
    decode_data_url_image,
    seed_derivative_project,
    solid_png_bytes,
    wire_derivative_generation,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

_SHEET_PATH = derivative_sheet_relative_path("character", "阿岚", "战斗装")


def _backend() -> DashScopeImageBackend:
    return DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")


def _routes(router, *, result_bytes: bytes):
    submit = router.post(GENERATION_URL).mock(
        return_value=httpx2.Response(
            200, json={"output": {"choices": [{"message": {"content": [{"image": RESULT_URL}]}}]}}
        )
    )
    router.get(RESULT_URL).mock(return_value=httpx2.Response(200, content=result_bytes))
    return submit


def _sent_images(submit) -> list[str]:
    content = request_json(only_request(submit))["input"]["messages"][0]["content"]
    return [item["image"] for item in content if "image" in item]


class TestDerivativeSheetGeneration:
    async def test_outbound_request_edits_the_ontology_sheet(self, tmp_path, monkeypatch):
        pm, project_path = seed_derivative_project(tmp_path)
        generator = build_generator(project_path, _backend())
        wire_derivative_generation(monkeypatch, pm, generator)

        with capture_http() as router:
            submit = _routes(router, result_bytes=solid_png_bytes(RESULT_IMAGE_RGB))
            await execute_derivative_sheet_task("character", "demo", "阿岚/战斗装", {}, task_id="task-1")

        content = request_json(only_request(submit))["input"]["messages"][0]["content"]
        prompt = next(item["text"] for item in content if "text" in item)
        assert "保持原图的版式" in prompt
        assert prompt.endswith("Avoid: 水印、多余文字、Logo")
        assert "Style:" not in prompt
        images = _sent_images(submit)
        assert len(images) == 1
        sent = decode_data_url_image(images[0])
        assert sent.size == OWNER_SHEET_SIZE
        assert close_to(sent.convert("RGB").getpixel((8, 8)), OWNER_LEFT_RGB)
        assert close_to(sent.convert("RGB").getpixel((88, 40)), OWNER_RIGHT_RGB)

    async def test_provider_changed_since_claim_is_raised_before_any_paid_call(self, tmp_path, monkeypatch):
        """执行入口解析出的 i2i 供应商与认领槽不一致：不发请求，交给 worker 改记录并回队。"""
        pm, project_path = seed_derivative_project(tmp_path)
        generator = build_generator(project_path, _backend())
        wire_derivative_generation(monkeypatch, pm, generator)

        with capture_http() as router:
            submit = _routes(router, result_bytes=solid_png_bytes(RESULT_IMAGE_RGB))
            with pytest.raises(DispatchProviderChanged) as caught:
                await execute_derivative_sheet_task(
                    "character", "demo", "阿岚/战斗装", {}, task_id="task-1", claimed_provider_id="dashscope"
                )

        assert (caught.value.claimed_provider_id, caught.value.actual_provider_id) == ("dashscope", "openai")
        assert not submit.called

    async def test_single_reference_model_with_closeup_selects_candidate_as_current(self, tmp_path, monkeypatch):
        from dataclasses import replace

        from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
        from lib.artifacts.artifact_manifest import ArtifactStatus
        from lib.artifacts.version_manager import VersionManager
        from lib.generation.generation_queue import claimed_media_task
        from lib.project.asset_derivatives import derivative_artifact_key
        from lib.project.asset_views import AssetViewTarget
        from server.services.tasks import derivative_sheet_tasks
        from tests.integration.server.services.tasks.generation_tasks_support import (
            fake_resolve_ctx,
            register_stale_visual_claim,
        )

        pm, project_path = seed_derivative_project(tmp_path)
        use_project_manager(monkeypatch, pm)
        closeup = AssetViewTarget("character", "阿岚", None, "closeup")
        closeup_file = project_path / closeup.path
        closeup_file.parent.mkdir(parents=True, exist_ok=True)
        closeup_file.write_bytes(solid_png_bytes((200, 150, 40)))
        pm.update_project("demo", closeup.select)
        register_stale_visual_claim(project_path, closeup.artifact_key, closeup.path)

        generator = build_generator(project_path, _backend())
        base_resolve = fake_resolve_ctx(generator)

        async def resolve_single_ref(*args, **kwargs):
            ctx = await base_resolve(*args, **kwargs)
            return replace(ctx, image_lane=replace(ctx.image, max_reference_images=1))

        monkeypatch.setattr(derivative_sheet_tasks, "get_project_manager", lambda: pm)
        monkeypatch.setattr(derivative_sheet_tasks, "resolve_generation_context", resolve_single_ref)

        generated = solid_png_bytes(RESULT_IMAGE_RGB)
        with capture_http() as router:
            submit = _routes(router, result_bytes=generated)
            with claimed_media_task.set(
                {
                    "project_name": "demo",
                    "task_id": "task-deriv-cand",
                    "task_type": "character_derivative",
                    "resource_id": "阿岚/战斗装",
                    "script_file": None,
                    "payload": {},
                    "candidate_group_id": "group-deriv-1",
                    "candidate_index": 1,
                    "batch_id": "batch-deriv-1",
                    "queued_at": "2027-01-02T00:00:00Z",
                }
            ):
                result = await execute_derivative_sheet_task(
                    "character", "demo", "阿岚/战斗装", {}, task_id="task-deriv-cand"
                )

        assert len(_sent_images(submit)) == 1
        assert result["version"] == 1
        assert result["file_path"] == _SHEET_PATH
        assert (project_path / _SHEET_PATH).read_bytes() == generated
        assert pm.load_project("demo")["characters"]["阿岚"]["derivatives"]["战斗装"]["character_sheet"] == _SHEET_PATH
        assert VersionManager(project_path).get_current_version("character_derivatives", "阿岚/战斗装") == 1
        assert (
            ArtifactCurrencyResolver(project_path)
            .compare(derivative_artifact_key("character", "阿岚", "战斗装"), artifact_path=_SHEET_PATH)
            .status
            == ArtifactStatus.CURRENT
        )


class TestDerivativeImageEdit:
    """衍生图的指令式编辑：输入是衍生自己的当前图，产出仍落在衍生的坐标上。"""

    @pytest.mark.parametrize(
        ("asset_type", "owner", "derivative", "instruction", "path"),
        [
            ("character", "阿岚", "战斗装", "把披风改成红色", _SHEET_PATH),
            ("scene", "客厅", "反打", "打开壁灯", "scenes/derivatives/客厅/反打.png"),
        ],
    )
    async def test_edit_consumes_the_derivative_current_image_and_bumps_its_version(
        self, tmp_path, monkeypatch, asset_type, owner, derivative, instruction, path
    ):
        pm, project_path = seed_derivative_project(
            tmp_path, asset_type=asset_type, owner=owner, derivative=derivative, description="改变光照"
        )
        generator = build_generator(project_path, _backend())
        wire_derivative_generation(monkeypatch, pm, generator)
        use_project_manager(monkeypatch, pm)

        generated = solid_png_bytes(RESULT_IMAGE_RGB)
        with capture_http() as router:
            _routes(router, result_bytes=generated)
            await execute_generation_task(
                {
                    "task_type": f"{asset_type}_derivative",
                    "project_name": "demo",
                    "resource_id": f"{owner}/{derivative}",
                    "payload": {},
                    "task_id": "task-1",
                }
            )

        edited = solid_png_bytes((240, 120, 20))
        with capture_http() as router:
            submit = _routes(router, result_bytes=edited)
            result = await execute_image_edit_task(
                "demo",
                f"{owner}/{derivative}",
                {"resource_type": f"{asset_type}_derivative", "prompt": instruction},
                task_id="task-2",
            )

        images = _sent_images(submit)
        assert len(images) == 1
        sent = decode_data_url_image(images[0]).convert("RGB")
        assert close_to(sent.getpixel((4, 4)), RESULT_IMAGE_RGB)
        assert close_to(sent.getpixel((28, 28)), RESULT_IMAGE_RGB)

        assert result["file_path"] == path
        assert result["version"] == 2
        assert (project_path / path).read_bytes() == edited


async def test_first_queued_view_lands_before_views_field_exists(tmp_path, monkeypatch):
    from server.services.tasks import asset_view_tasks
    from tests.integration.server.services.tasks.generation_tasks_support import fake_resolve_ctx

    pm, root = seed_derivative_project(tmp_path)
    use_project_manager(monkeypatch, pm)
    generator = build_generator(root, _backend())
    monkeypatch.setattr(asset_view_tasks, "resolve_generation_context", fake_resolve_ctx(generator))
    data = solid_png_bytes(RESULT_IMAGE_RGB)
    with capture_http() as router:
        submit = _routes(router, result_bytes=data)
        result = await execute_generation_task(
            {
                "project_name": "demo",
                "task_id": "view-first",
                "task_type": "character_view",
                "resource_id": "阿岚/base/back",
                "payload": {"slots": ["back"]},
            }
        )
    assert len(_sent_images(submit)) == 1
    assert result.get("file_path") == "characters/views/阿岚/base/back.png"
    assert (root / result["file_path"]).read_bytes() == data
