"""参考资产与真实文件、产物清单及读侧的衔接。"""

import json
from pathlib import Path

import pytest

from lib.script.reference_video.request_projection import (
    FilesystemReferenceAssets,
    project_reference_unit_request,
    resolve_reference_assets,
)
from lib.script.reference_video.unit_capabilities import evaluate_reference_unit_capabilities
from tests.factories import activate_reference_project
from tests.fakes import fake_reference_request_facts


def test_asset_adapter_prefers_sheets_and_preserves_missing_candidates(tmp_path: Path) -> None:
    for rel in ("products/bag-sheet.png", "products/bag-original.png", "characters/a.png"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"image")
    project = {
        "products": {
            "手袋": {
                "product_sheet": "products/bag-sheet.png",
                "reference_images": ["products/bag-original.png"],
            }
        },
        "characters": {"阿离": {"character_sheet": "characters/a.png"}},
        "scenes": {"大厅": {"scene_sheet": "scenes/missing.png"}},
    }
    unit = {"text": "@[大厅] 里，@[手袋] 摆在台面上，@[阿离] 走近。"}

    assets = resolve_reference_assets(project, tmp_path, unit)

    assert [(item.reference.type, item.kind, item.path.name) for item in assets] == [
        ("scene", "sheet", "missing.png"),
        ("product", "sheet", "bag-sheet.png"),
        ("character", "sheet", "a.png"),
    ]
    availability = FilesystemReferenceAssets(tmp_path)
    assert [availability.is_available(item) for item in assets] == [False, True, True]


def test_asset_adapter_falls_back_to_all_original_images_without_a_sheet(tmp_path: Path) -> None:
    """没有资产图时退到该资产登记的全部原图，按声明顺序。"""
    for rel in ("products/bag-1.png", "products/bag-2.png"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"image")
    project = {"products": {"手袋": {"reference_images": ["products/bag-1.png", "products/bag-2.png"]}}}

    assets = resolve_reference_assets(project, tmp_path, {"text": "@[手袋] 特写。"})

    assert [(item.kind, item.path.name) for item in assets] == [
        ("original", "bag-1.png"),
        ("original", "bag-2.png"),
    ]


def _activated_project_with_unclaimed_sheet(tmp_path: Path) -> dict:
    """已激活产物清单的项目：张三的图由补录认领；李四的图在盘上、路径已登记，但清单从未认领。"""
    (tmp_path / "characters").mkdir()
    (tmp_path / "characters" / "张三.png").write_bytes(b"image")
    project = activate_reference_project(
        tmp_path, {"characters": {"张三": {"description": "x", "character_sheet": "characters/张三.png"}}}
    )
    project["characters"]["李四"] = {"description": "y", "character_sheet": "characters/李四.png"}
    (tmp_path / "characters" / "李四.png").write_bytes(b"image")
    (tmp_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    return project


@pytest.mark.usefixtures("bound_db_factory")
async def test_production_entry_treats_an_unclaimed_sheet_as_unavailable_like_the_read_side(tmp_path: Path) -> None:
    """生产投影入口按产物清单认领判可用：图在盘上但清单未认领的引用落 i2v，与读侧逐单元结论同桶。"""
    project = _activated_project_with_unclaimed_sheet(tmp_path)
    claimed = {"unit_id": "E1U1", "text": "@[张三] 推门。", "duration_seconds": 8}
    unclaimed = {"unit_id": "E1U2", "text": "@[李四] 回头。", "duration_seconds": 8}
    script = {"episode": 1, "generation_mode": "reference_video", "video_units": [claimed, unclaimed]}
    lookup = fake_reference_request_facts(durations=(8, 16))

    projections = [
        await project_reference_unit_request(
            project=project, script=script, unit=unit, project_path=tmp_path, request_facts_lookup=lookup
        )
        for unit in (claimed, unclaimed)
    ]
    capabilities = await evaluate_reference_unit_capabilities(
        project, tmp_path, [claimed, unclaimed], request_facts=lookup
    )

    assert [projection.hydrated_generation_type for projection in projections] == ["r2v", "i2v"]
    assert [capability.generation_type for capability in capabilities] == ["r2v", "i2v"]
    assert projections[0].blocking_problems == ()
    assert [problem.code for problem in projections[1].blocking_problems] == [
        "reference_asset_missing",
        "reference_capability_changed",
    ]
    assert dict(projections[1].problems[0].params)["missing"] == (("character", "李四"),)
