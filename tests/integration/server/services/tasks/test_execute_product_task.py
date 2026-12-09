"""Tests for execute_product_task."""

import pytest

from lib.backends.image_errors import ImageCapabilityError
from lib.infra.api_errors import BadRequestError
from server.services.tasks import generation_tasks
from tests.fakes import use_generation_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    fake_resolve_ctx,
    mutate_project_json,
    seed_real_task_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestGenerationTasks:
    async def test_execute_product_task_injects_reference_images(self, tmp_path, monkeypatch):
        """product sheet 生成把用户上传原图作为参考注入（标准化整理的输入），描述取自存储的条目；
        完成后回写 product_sheet。"""
        pm, project_path = seed_real_task_project(tmp_path)
        fake_generator = FakeGenerator(project_path)

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        result = await generation_tasks.execute_product_task("demo", "保温杯", {"prompt": "入队时的旧描述"})
        assert result["resource_type"] == "products"
        assert result["file_path"] == "products/保温杯.png"
        assert pm.load_project("demo")["products"]["保温杯"]["product_sheet"] == "products/保温杯.png"

        call = fake_generator.image_calls[0]
        assert len(call["reference_images"]) == 1
        [sent] = [reference["image"] for reference in call["reference_images"]]
        assert sent.name == "0000-保温杯_1.jpg"
        assert not sent.is_relative_to(project_path)
        assert call["reference_sources"][str(sent)] == project_path / "products" / "refs" / "保温杯_1.jpg"
        assert fake_generator.image_reference_bytes[0] == [b"jpg"]
        assert "商品「保温杯」的标准资产图。" in call["prompt"]
        assert "不锈钢保温杯" in call["prompt"]
        assert "入队时的旧描述" not in call["prompt"]
        assert call["prompt"].endswith("Avoid: 出镜人物、水印、多余文字、Logo")
        assert "Style:" not in call["prompt"]

    async def test_execute_product_task_without_refs_is_t2i(self, tmp_path, monkeypatch):
        pm, project_path = seed_real_task_project(tmp_path)
        mutate_project_json(project_path, lambda p: p["products"]["保温杯"].__setitem__("reference_images", []))
        fake_generator = FakeGenerator(project_path)

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator))

        await generation_tasks.execute_product_task("demo", "保温杯", {})
        assert fake_generator.image_calls[0]["reference_images"] is None

    @pytest.mark.parametrize(
        "unreadable",
        ["products/refs/缺失.jpg", "../outside.jpg", "products/refs/../../../outside.jpg", "products/refs"],
    )
    async def test_unreadable_original_is_refused_before_any_provider_call(self, tmp_path, monkeypatch, unreadable):
        """声明了却读不到的原图（缺失、越出项目目录、是目录）在提交供应商前拒绝，不静默少图。"""
        pm, project_path = seed_real_task_project(tmp_path)
        (tmp_path / "outside.jpg").write_bytes(b"jpg")
        mutate_project_json(
            project_path,
            lambda p: p["products"]["保温杯"].__setitem__(
                "reference_images", ["products/refs/保温杯_1.jpg", unreadable]
            ),
        )
        fake_generator = FakeGenerator(project_path)
        lanes: list[dict] = []

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, seen_lane_requests=lanes))

        with pytest.raises(BadRequestError) as excinfo:
            await generation_tasks.execute_product_task("demo", "保温杯", {})

        assert excinfo.value.key == "asset_original_missing"
        assert excinfo.value.params["gaps"] == [
            {"code": "asset_original_missing", "asset_type": "product", "name": "保温杯"}
        ]
        assert lanes == []
        assert fake_generator.image_calls == []
        assert pm.load_project("demo")["products"]["保温杯"]["product_sheet"] == ""

    async def test_product_references_are_clamped_to_the_provider_limit(self, tmp_path, monkeypatch):
        pm, project_path = seed_real_task_project(tmp_path)
        (project_path / "products" / "refs" / "保温杯_2.jpg").write_bytes(b"jpg2")
        mutate_project_json(
            project_path,
            lambda p: p["products"]["保温杯"].__setitem__(
                "reference_images", ["products/refs/保温杯_1.jpg", "products/refs/保温杯_2.jpg"]
            ),
        )
        fake_generator = FakeGenerator(project_path)

        use_project_manager(monkeypatch, pm)
        use_generation_context(monkeypatch, fake_resolve_ctx(fake_generator, image_max_reference_images=1))

        with pytest.raises(ImageCapabilityError) as exc:
            await generation_tasks.execute_product_task("demo", "保温杯", {})
        assert exc.value.code == "image_reference_images_exceeded"
        assert exc.value.params["count"] == 2
        assert not fake_generator.image_calls
