"""分镜与资产按目标模型校验参考图和说话人。"""

import asyncio
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import active_artifact_currency_resolver
from lib.config.resolver import ConfigResolver
from lib.generation.spec import generation_options
from lib.material.materials import create_project_material_from_file
from server.services.admission.asset_prompt_preview import render_asset_prompt
from server.services.admission.prompt_preview import preview_item_prompts
from server.services.admission.storyboard_batch import plan_storyboard_image_batch
from tests.factories import image_bytes
from tests.fakes import use_image_admission_context
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    fake_resolve_ctx,
    mutate_script_json,
    seed_ad_task_project,
    seed_current_storyboard,
    seed_real_task_project,
)


async def _create_material(root: Path, tmp_path: Path, data: bytes, filename: str):
    source = tmp_path / filename
    await asyncio.to_thread(source.write_bytes, data)
    return await create_project_material_from_file(root, source, name=source.stem)


@pytest.fixture
def image_limits(monkeypatch):
    async def resolve(*args, project, **kwargs):
        limit = {"test/small": 1, "test/large": 3}[project["image_provider_i2i"]]
        return await fake_resolve_ctx(FakeGenerator(), image_max_reference_images=limit)(
            *args, project=project, **kwargs
        )

    use_image_admission_context(monkeypatch, resolve)


@pytest.mark.usefixtures("image_limits")
@pytest.mark.parametrize("override", [None, "test/large"])
async def test_asset_preview_uses_product_override(tmp_path, override):
    pm, root = seed_real_task_project(tmp_path, project_overrides={"image_provider_i2i": "test/small"})
    project = pm.load_project("demo")
    second = "products/refs/保温杯_2.jpg"
    (root / second).write_bytes(b"jpg2")
    product = project["products"]["保温杯"]
    product["reference_images"].append(second)
    if override:
        product["image_model"] = override
    preview = await render_asset_prompt(
        "demo", project, root, asset_type="product", asset_key="保温杯", derivative_key=None, description="新杯"
    )
    if override:
        assert preview.text
        assert "新杯" in preview.text
    else:
        assert preview.unavailable == "image_reference_images_exceeded"
        assert preview.unavailable_params["limit"] == 1


@pytest.mark.usefixtures("image_limits")
async def test_storyboard_preview_limits_references_by_shot_model(tmp_path):
    pm, root = seed_real_task_project(
        tmp_path, project_overrides={"image_provider_i2i": "test/large"}, register_sheets=True
    )
    mutate_script_json(root, lambda script: script["segments"][1].update(image_model="test/small"))
    result = await preview_item_prompts("demo", "episode_1.json", "E1S02", projects=pm)
    assert result.storyboard_image.unavailable == "image_reference_images_exceeded"
    assert result.storyboard_image.max_reference_images == 1


@pytest.mark.usefixtures("image_limits")
@pytest.mark.parametrize(("model", "overflow"), [("test/large", "B"), ("test/small", "祠堂, A, B")])
async def test_storyboard_limit_reports_only_overflow_in_combined_order(tmp_path, bound_db_factory, model, overflow):
    pm, root = seed_real_task_project(tmp_path, project_overrides={"image_provider_i2i": model}, register_sheets=True)
    project = pm.load_project("demo")
    script = pm.load_script("demo", "episode_1.json")
    script["segments"][1]["props"] = []
    a = await _create_material(root, tmp_path, image_bytes(1), "A.png")
    b = await _create_material(root, tmp_path, image_bytes(2), "B.png")
    overflow = overflow.replace("A", a.id).replace("B", b.id)
    with generation_options.set(
        {"reference_inputs": [{"kind": "material", "material_id": item.id} for item in (a, b, a)]}
    ):
        plan = await plan_storyboard_image_batch(
            project_name="demo",
            project=project,
            script=script,
            script_file="episode_1.json",
            requested_ids=["E1S02"],
            episode=1,
            resolver=active_artifact_currency_resolver(root, project),
            project_path=root,
            capabilities=ConfigResolver(bound_db_factory),
        )
    (item,) = plan.preflight.items
    assert item.problem is not None
    assert item.problem.params["count"] == 4
    assert item.problem.params["names"] == overflow


@pytest.mark.parametrize(
    ("mode", "key", "model", "with_voice"),
    [
        ("ad", "shot", None, True),
        ("drama", "scene", None, True),
        ("drama", "scene", "minimax/MiniMax-Hailuo-2.3", False),
    ],
)
async def test_storyboard_preview_uses_target_audio_capability(
    tmp_path, bound_db_factory, mode, key, model, with_voice
):
    shot = {f"{key}_id": "E1S01", "video_prompt": '<say who="Lin">等我。</say>', "video_model": model}
    pm, _ = seed_real_task_project(
        tmp_path,
        project_overrides={
            "content_mode": mode,
            "video_provider_i2v": "ark/doubao-seedance-2-0-260128",
            "video_generate_audio": True,
            "characters": {"Lin": {"description": "Lead", "voice_style": "低沉"}},
        },
        script={"episode": 1, "content_mode": mode, f"{key}s": [shot]},
    )
    result = await preview_item_prompts("demo", "episode_1.json", "E1S01", projects=pm)
    assert result.video.text
    assert "等我" in result.video.text
    assert ("Lin的声音特征：低沉" in result.video.text) is with_voice


async def test_storyboard_preview_numbers_all_images_including_continuity_and_temporary_material(
    tmp_path, bound_db_factory, monkeypatch
):
    pm, root = seed_ad_task_project(tmp_path, with_sheet=True)
    seed_current_storyboard(root)
    mutate_script_json(
        root,
        lambda script: script["shots"][1].update(
            props=["玉佩"],
            shot_reference={"episode": 1, "shot_id": "E1S01"},
            image_prompt="@[Alice]在@[祠堂]展示@[保温杯]和@[玉佩]",
        ),
    )
    material = await _create_material(root, tmp_path, image_bytes(3), "ref.png")
    use_image_admission_context(monkeypatch, fake_resolve_ctx(FakeGenerator(), image_max_reference_images=7))
    preview = await preview_item_prompts(
        "demo", "episode_1.json", "E1S02", projects=pm, extra_ref_material_ids=[material.id]
    )
    side = preview.storyboard_image
    assert side.text
    assert "Reference_Images:" in side.text
    assert "图3在图4展示图1和图5" in side.text
    assert "图6为连戏参考图" in side.text
    assert "图7为补充参考图" in side.text
    assert side.reference_count == 7
    assert [(r["index"], r["logical_type"], r["label"], r["path"]) for r in side.references] == [
        (1, "product", "保温杯", "products/保温杯.png"),
        (2, "product", "保温杯", "products/refs/保温杯_1.jpg"),
        (3, "character", "Alice", "characters/Alice.png"),
        (4, "scene", "祠堂", "scenes/祠堂.png"),
        (5, "prop", "玉佩", "props/玉佩.png"),
        (6, "storyboard", "E1S01", "storyboards/scene_E1S01.png"),
        (7, "material", "ref", material.relative_path),
    ]
    assert side.references[-1]["material_id"] == material.id
    invalid = await preview_item_prompts(
        "demo", "episode_1.json", "E1S02", projects=pm, extra_ref_material_ids=["missing"]
    )
    assert invalid.storyboard_image.unavailable == "prompt_preview_invalid"


async def test_hold_storyboard_extra_slots_materializes_global_material(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import lib.generation.free_generation as free_gen
    from lib.generation.spec import ReferenceInput

    data_root = tmp_path / "data"
    rel = "global_materials/gm1.png"
    target = data_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    ensured: list[tuple[object, str]] = []

    async def fake_get_global(_key: str):
        return SimpleNamespace(media_type="image", relative_path=rel)

    async def fake_ensure(root, relative_path: str):
        import asyncio

        ensured.append((root, relative_path))
        await asyncio.to_thread(target.write_bytes, b"img")

    monkeypatch.setattr(free_gen, "get_project_manager", lambda: SimpleNamespace(data_root=data_root))
    monkeypatch.setattr(free_gen, "get_global_material", fake_get_global)
    monkeypatch.setattr(free_gen, "ensure_global_material_file", fake_ensure)

    ref = ReferenceInput(kind="global_material", material_id="gm1")
    async with free_gen.hold_storyboard_extra_slots(tmp_path / "proj", [ref]) as slots:
        assert len(slots) == 1
        assert slots[0].path == target
        assert target.exists()
    assert ensured == [(data_root, rel)]
